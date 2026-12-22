"""Core-database job repository bridging ``app.jobs`` to the core ``job`` table.

``app.jobs`` ships its own ``JobStore`` (``SqliteJobStore`` / ``job_queue``)
while core owns the ``job`` table, the ``event`` log and the ``render`` table.
This module implements the ``jobs.models.JobStore`` protocol directly on the
core ``Database`` so that a single transaction atomically updates:

* ``gen_job`` (job state machine document, job-queue storage),
* the core ``job`` table row (mirror for ``GET /api/v1/jobs`` and audits),
* the core ``render`` row / ``gen_render`` record state,
* the core ``event`` log (``job.queued`` / ``job.started`` / ``job.done`` / ``job.failed``).

No core/engine file is modified: the bridge lives entirely here.
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from app.core import events
from app.core.db import Database
from app.jobs.models import Job, JobState, NotFound, VersionConflict

from .util import redact

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS gen_job (
        id TEXT PRIMARY KEY,
        state TEXT NOT NULL,
        version INTEGER NOT NULL,
        idempotency_key TEXT UNIQUE,
        data_json TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS gen_job_state_idx ON gen_job(state)",
    """CREATE TABLE IF NOT EXISTS gen_render (
        id TEXT PRIMARY KEY,
        shot_id TEXT,
        series_id TEXT,
        type TEXT NOT NULL,
        version INTEGER NOT NULL,
        job_id TEXT,
        prompt TEXT,
        seed INTEGER,
        frames INTEGER,
        fps REAL,
        engine TEXT,
        engine_version TEXT,
        checkpoint TEXT,
        preset TEXT,
        lora_json TEXT NOT NULL DEFAULT '[]',
        lora_specified INTEGER NOT NULL DEFAULT 0,
        observed_checkpoint TEXT,
        observed_preset TEXT,
        observed_lora_json TEXT,
        sampling_json TEXT NOT NULL DEFAULT '{}',
        refs_json TEXT NOT NULL DEFAULT '[]',
        provider TEXT,
        model TEXT,
        audio_mode TEXT,
        audio_path TEXT,
        status TEXT NOT NULL,
        stale INTEGER NOT NULL DEFAULT 0,
        stale_reason TEXT,
        superseded_by TEXT,
        output_path TEXT,
        engine_sidecar_path TEXT,
        sidecar_path TEXT,
        sidecar_sha256 TEXT,
        elapsed REAL,
        error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        finished_at TEXT,
        deleted_at TEXT,
        deleted_by TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS gen_render_shot_idx ON gen_render(shot_id, type, version)",
    """CREATE TABLE IF NOT EXISTS gen_model_route (
        task TEXT PRIMARY KEY,
        targets_json TEXT NOT NULL,
        local_only INTEGER NOT NULL DEFAULT 0,
        budget_json TEXT,
        timeout REAL,
        version INTEGER NOT NULL DEFAULT 1,
        updated_by TEXT,
        updated_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS gen_usage_meta (
        call_id TEXT PRIMARY KEY,
        task TEXT,
        series_id TEXT
    )""",
)

TERMINAL_STATES = frozenset(
    {JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED}
)


def init_schema(database: Database) -> None:
    with database.write() as db:
        for statement in SCHEMA:
            db.execute(statement)
        # Migration for databases created before sidecar checksums were tracked.
        columns = {
            row["name"] for row in db.execute("PRAGMA table_info(gen_render)").fetchall()
        }
        if "sidecar_sha256" not in columns:
            db.execute("ALTER TABLE gen_render ADD COLUMN sidecar_sha256 TEXT")
        if "preset" not in columns:
            db.execute("ALTER TABLE gen_render ADD COLUMN preset TEXT")
        if "lora_specified" not in columns:
            db.execute(
                "ALTER TABLE gen_render ADD COLUMN lora_specified INTEGER NOT NULL DEFAULT 0"
            )
        if "observed_checkpoint" not in columns:
            db.execute("ALTER TABLE gen_render ADD COLUMN observed_checkpoint TEXT")
        if "observed_preset" not in columns:
            db.execute("ALTER TABLE gen_render ADD COLUMN observed_preset TEXT")
        if "observed_lora_json" not in columns:
            db.execute("ALTER TABLE gen_render ADD COLUMN observed_lora_json TEXT")
        if "deleted_at" not in columns:
            db.execute("ALTER TABLE gen_render ADD COLUMN deleted_at TEXT")
        if "deleted_by" not in columns:
            db.execute("ALTER TABLE gen_render ADD COLUMN deleted_by TEXT")
        core_tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='render'"
            ).fetchall()
        }
        if "render" in core_tables:
            core_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(render)").fetchall()
            }
            if "deleted_at" not in core_columns:
                db.execute("ALTER TABLE render ADD COLUMN deleted_at TEXT")
            if "deleted_by" not in core_columns:
                db.execute("ALTER TABLE render ADD COLUMN deleted_by TEXT")


def iso_ts(ts: float | None) -> str | None:
    """SQLite CURRENT_TIMESTAMP-compatible UTC timestamp."""
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M:%S")


def now_iso() -> str:
    return iso_ts(time.time())  # type: ignore[return-value]


def render_dict(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    d["lora"] = json.loads(d.pop("lora_json") or "[]")
    d["lora_specified"] = bool(d.get("lora_specified"))
    observed_lora_json = d.pop("observed_lora_json", None)
    d["observed_lora"] = (
        json.loads(observed_lora_json) if observed_lora_json is not None else None
    )
    d["sampling"] = json.loads(d.pop("sampling_json") or "{}")
    d["refs"] = json.loads(d.pop("refs_json") or "[]")
    d["stale"] = bool(d.get("stale"))
    return d


class CoreJobStore:
    """``jobs.models.JobStore`` implemented on the core SQLite database."""

    def __init__(self, database: Database) -> None:
        self.db = database

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def _series(job: Job) -> str | None:
        return job.payload.get("series_id")

    @staticmethod
    def _render_id(job: Job) -> str | None:
        return job.payload.get("render_id")

    @staticmethod
    def _target(job: Job) -> str:
        return str(job.payload.get("target") or job.payload.get("shot_id") or job.payload.get("render_id") or "")

    def _event_payload(self, job: Job, **extra: Any) -> dict[str, Any]:
        payload = {
            "kind": job.kind,
            "render_id": self._render_id(job),
            "shot_id": job.payload.get("shot_id"),
            "engine": job.payload.get("engine"),
            "render_type": job.payload.get("type"),
            "is_redo": job.is_redo,
        }
        payload.update(extra)
        return payload

    # -- JobStore protocol ----------------------------------------------
    def insert(self, job: Job) -> Job:
        with self.db.write() as db:
            stored, _ = self.insert_into(db, job)
            return stored

    def insert_into(self, db, job: Job) -> tuple[Job, int | None]:
        """Insert inside an existing write transaction; returns (job, event cursor)."""
        if job.idempotency_key:
            row = db.execute(
                "SELECT data_json FROM gen_job WHERE idempotency_key=?",
                (job.idempotency_key,),
            ).fetchone()
            if row is not None:
                return Job.from_dict(json.loads(row["data_json"])), None
        db.execute(
            "INSERT INTO gen_job(id,state,version,idempotency_key,data_json) VALUES(?,?,?,?,?)",
            (
                job.id,
                job.state.value,
                job.version,
                job.idempotency_key,
                json.dumps(job.to_dict()),
            ),
        )
        self._mirror_core_job(db, job)
        cursor = events.append(
            db,
            "job.queued",
            job.id,
            self._event_payload(
                job, state=job.state.value, reason="submitted", priority=job.priority
            ),
            self._series(job),
        )
        return job, cursor

    def get(self, job_id: str) -> Job:
        with self.db.connect() as db:
            row = db.execute(
                "SELECT data_json FROM gen_job WHERE id=?", (job_id,)
            ).fetchone()
        if row is None:
            raise NotFound(job_id)
        return Job.from_dict(json.loads(row["data_json"]))

    def find_by_idempotency_key(self, key: str) -> Job | None:
        with self.db.connect() as db:
            row = db.execute(
                "SELECT data_json FROM gen_job WHERE idempotency_key=?", (key,)
            ).fetchone()
        return Job.from_dict(json.loads(row["data_json"])) if row else None

    def list(self, state: JobState | None = None) -> list[Job]:
        with self.db.connect() as db:
            if state is None:
                rows = db.execute("SELECT data_json FROM gen_job").fetchall()
            else:
                rows = db.execute(
                    "SELECT data_json FROM gen_job WHERE state=?", (state.value,)
                ).fetchall()
        return [Job.from_dict(json.loads(r["data_json"])) for r in rows]

    def compare_and_set(self, job: Job, expected_version: int) -> Job:
        with self.db.write() as db:
            row = db.execute(
                "SELECT data_json FROM gen_job WHERE id=?", (job.id,)
            ).fetchone()
            if row is None:
                raise NotFound(job.id)
            cur = db.execute(
                "UPDATE gen_job SET state=?,version=?,data_json=? WHERE id=? AND version=?",
                (
                    job.state.value,
                    job.version,
                    json.dumps(job.to_dict()),
                    job.id,
                    expected_version,
                ),
            )
            if cur.rowcount == 0:
                raise VersionConflict(f"{job.id}: expected v{expected_version}")
            previous = Job.from_dict(json.loads(row["data_json"]))
            self._mirror_core_job(db, job)
            self._emit_transition(db, previous, job)
            self._sync_render(db, previous, job)
            return job

    # -- core mirrors ----------------------------------------------------
    def _mirror_core_job(self, db, job: Job) -> None:
        values = (
            self._series(job),
            job.kind,
            self._target(job),
            job.priority,
            job.state.value,
            job.lease_token,
            job.lease_expires_at,
            job.heartbeat_at,
            job.consecutive_failures,
            job.idempotency_key,
            redact(job.last_error, 500),
            iso_ts(job.started_at),
            iso_ts(job.finished_at),
        )
        exists = db.execute("SELECT 1 FROM job WHERE id=?", (job.id,)).fetchone()
        if exists:
            db.execute(
                """UPDATE job SET series_id=?,type=?,target=?,priority=?,status=?,lease_token=?,
                lease_expires_at=?,heartbeat_at=?,retry_count=?,idempotency_key=?,error=?,
                started_at=?,finished_at=? WHERE id=?""",
                (*values, job.id),
            )
        else:
            # Job creation always starts unstarted (queued); started_at/finished_at
            # are filled by the UPDATE path once the scheduler advances the job.
            db.execute(
                """INSERT INTO job(id,series_id,type,target,priority,status,lease_token,
                lease_expires_at,heartbeat_at,retry_count,idempotency_key,error,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (job.id, *values[:11], iso_ts(job.created_at) or now_iso()),
            )

    def _emit_transition(self, db, previous: Job, job: Job) -> None:
        if job.state is not previous.state:
            if job.state is JobState.RUNNING:
                kind = "job.started"
            elif job.state is JobState.SUCCEEDED:
                kind = "job.done"
            elif job.state in (JobState.FAILED, JobState.PARKED, JobState.CANCELLED):
                kind = "job.failed"
            elif job.state is JobState.QUEUED:
                kind = "job.queued"
            else:  # pragma: no cover - defensive
                kind = None
            if kind is not None:
                extra: dict[str, Any] = {
                    "state": job.state.value,
                    "previous_state": previous.state.value,
                    "attempts": job.attempts,
                }
                if job.last_error:
                    extra["error"] = redact(job.last_error)
                if kind == "job.queued":
                    extra["reason"] = "requeued"
                    extra["retry"] = job.consecutive_failures
                if kind == "job.done" and job.result:
                    extra.update(
                        {
                            "frames": job.result.get("frames"),
                            "elapsed": job.result.get("elapsed"),
                            "output": job.result.get("output_path"),
                            "sidecar": job.result.get("sidecar_path"),
                            "render_sidecar": job.result.get("render_sidecar_path"),
                            "render_sidecar_sha256": job.result.get("render_sidecar_sha256"),
                        }
                    )
                if job.state is JobState.CANCELLED:
                    extra["cancelled"] = True
                events.append(
                    db,
                    kind,
                    job.id,
                    self._event_payload(job, **extra),
                    self._series(job),
                )

    def _sync_render(self, db, previous: Job, job: Job) -> None:
        rid = self._render_id(job)
        if not rid:
            return
        if db.execute("SELECT 1 FROM gen_render WHERE id=?", (rid,)).fetchone() is None:
            return
        now = now_iso()
        error = redact(job.last_error, 500)
        if job.state is JobState.RUNNING and previous.state is not JobState.RUNNING:
            db.execute(
                "UPDATE gen_render SET status='running', updated_at=? WHERE id=? AND status NOT IN ('stale')",
                (now, rid),
            )
            db.execute("UPDATE render SET status='running' WHERE id=? AND status<>'stale'", (rid,))
        elif job.state is JobState.SUCCEEDED:
            result = dict(job.result or {})
            meta = result.get("metadata") or {}
            db.execute(
                """UPDATE gen_render SET status='succeeded', output_path=?, engine_sidecar_path=?,
                elapsed=?, error=NULL, engine_version=COALESCE(engine_version, ?),
                sidecar_path=COALESCE(?, sidecar_path),
                sidecar_sha256=COALESCE(?, sidecar_sha256), updated_at=?,
                finished_at=? WHERE id=?""",
                (
                    result.get("output_path"),
                    result.get("sidecar_path"),
                    result.get("elapsed"),
                    meta.get("version") if isinstance(meta, Mapping) else None,
                    result.get("render_sidecar_path"),
                    result.get("render_sidecar_sha256"),
                    now,
                    now,
                    rid,
                ),
            )
            db.execute(
                "UPDATE render SET status='succeeded', path=? WHERE id=?",
                (result.get("output_path"), rid),
            )
            attribution = (
                result.get("attribution")
                if isinstance(result.get("attribution"), Mapping)
                else {}
            )
            if attribution:
                source = (
                    attribution.get("source")
                    if isinstance(attribution.get("source"), Mapping)
                    else {}
                )

                def _observed(field: str, actual_sources: tuple[str, ...]):
                    if source.get(field) not in actual_sources:
                        return None
                    return attribution.get(field)

                actual_sources = ("engine", "serve_preset", "serve_profile")
                observed_checkpoint = _observed("checkpoint", actual_sources)
                observed_preset = _observed("preset", actual_sources)
                observed_lora = _observed("lora", actual_sources)
                observed_lora_json = (
                    json.dumps(observed_lora)
                    if isinstance(observed_lora, list)
                    else None
                )
                db.execute(
                    """UPDATE gen_render SET observed_checkpoint=?,
                    observed_preset=?, observed_lora_json=? WHERE id=?""",
                    (
                        observed_checkpoint if isinstance(observed_checkpoint, str) else None,
                        observed_preset if isinstance(observed_preset, str) else None,
                        observed_lora_json,
                        rid,
                    ),
                )
        elif job.state is JobState.CANCELLED:
            db.execute(
                "UPDATE gen_render SET status='cancelled', error=?, updated_at=?, finished_at=? WHERE id=?",
                (error or "cancelled", now, now, rid),
            )
            db.execute("UPDATE render SET status='cancelled' WHERE id=?", (rid,))
        elif job.state in (JobState.FAILED, JobState.PARKED):
            db.execute(
                "UPDATE gen_render SET status='failed', error=?, updated_at=?, finished_at=? WHERE id=?",
                (error or job.state.value, now, now, rid),
            )
            db.execute("UPDATE render SET status='failed' WHERE id=?", (rid,))
        elif job.state is JobState.QUEUED and previous.state is not JobState.QUEUED:
            db.execute(
                "UPDATE gen_render SET status='queued', error=?, updated_at=? WHERE id=? AND status NOT IN ('succeeded','cancelled')",
                (error, now, rid),
            )
            db.execute("UPDATE render SET status='queued' WHERE id=?", (rid,))
