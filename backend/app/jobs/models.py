"""Job model, state machine and store protocol (self-contained)."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from typing import Any, Protocol


class JobState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    PARKED = "parked"
    CANCELLED = "cancelled"


TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.QUEUED: frozenset({JobState.RUNNING, JobState.CANCELLED}),
    JobState.RUNNING: frozenset(
        {JobState.SUCCEEDED, JobState.FAILED, JobState.QUEUED, JobState.PARKED, JobState.CANCELLED}
    ),
    JobState.PARKED: frozenset({JobState.QUEUED, JobState.CANCELLED}),
    JobState.FAILED: frozenset({JobState.QUEUED}),  # manual retry
    JobState.SUCCEEDED: frozenset(),
    JobState.CANCELLED: frozenset(),
}
TERMINAL = frozenset({JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED})


class JobError(Exception):
    pass


class VersionConflict(JobError):
    """expected_version did not match the stored version (maps to HTTP 409)."""


class InvalidTransition(JobError):
    pass


class LeaseError(JobError):
    """Missing/mismatched lease token, or the lease already expired."""


class NotFound(JobError):
    pass


@dataclass(frozen=True)
class Job:
    id: str
    kind: str = "render"
    payload: Mapping[str, Any] = field(default_factory=dict)
    state: JobState = JobState.QUEUED
    priority: int = 0  # higher runs first
    created_at: float = 0.0
    available_at: float = 0.0  # backoff gate
    attempts: int = 0
    consecutive_failures: int = 0
    max_attempts: int = 3
    version: int = 1
    worker_id: str | None = None
    lease_token: str | None = None
    lease_expires_at: float | None = None
    heartbeat_at: float | None = None
    idempotency_key: str | None = None
    group_key: str | None = None  # checkpoint/model grouping
    is_redo: bool = False
    cancel_requested: bool = False
    # GPU gate declaration
    vram_mb: int = 0
    gpu_mode: str = "shared"  # shared | exclusive
    preemptible: bool = False
    last_error: str | None = None
    result: Mapping[str, Any] | None = None
    started_at: float | None = None
    finished_at: float | None = None

    def evolve(self, **changes: Any) -> Job:
        """Return a copy with ``version`` bumped; validates the state transition."""
        new_state = changes.get("state")
        if new_state is not None and new_state != self.state:
            if new_state not in TRANSITIONS[self.state]:
                raise InvalidTransition(f"{self.state.value} -> {new_state.value}")
        return replace(self, **changes, version=self.version + 1)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["state"] = self.state.value
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Job:
        d = dict(data)
        d["state"] = JobState(d["state"])
        return cls(**d)


class JobStore(Protocol):
    def insert(self, job: Job) -> Job:
        """Insert; if ``idempotency_key`` already exists return the existing job instead."""

    def get(self, job_id: str) -> Job: ...

    def find_by_idempotency_key(self, key: str) -> Job | None: ...

    def list(self, state: JobState | None = None) -> list[Job]: ...

    def compare_and_set(self, job: Job, expected_version: int) -> Job:
        """Persist ``job`` iff stored version == expected_version, else VersionConflict."""
