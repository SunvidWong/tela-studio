"""SQLite JobStore. Table name is injectable (default ``job_queue``) to avoid core clashes."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from pathlib import Path

from .models import Job, JobState, NotFound, VersionConflict

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class SqliteJobStore:
    def __init__(self, path: str | Path = ":memory:", *, table: str = "job_queue") -> None:
        if not _IDENT.match(table):
            raise ValueError(f"invalid table name: {table!r}")
        self._table = table
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            f"""CREATE TABLE IF NOT EXISTS {table} (
                id TEXT PRIMARY KEY,
                state TEXT NOT NULL,
                version INTEGER NOT NULL,
                idempotency_key TEXT,
                data TEXT NOT NULL
            )"""
        )
        self._conn.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_idem ON {table}(idempotency_key) "
            "WHERE idempotency_key IS NOT NULL"
        )
        self._conn.execute(f"CREATE INDEX IF NOT EXISTS {table}_state ON {table}(state)")

    def close(self) -> None:
        self._conn.close()

    @staticmethod
    def _load(row: tuple) -> Job:
        return Job.from_dict(json.loads(row[0]))

    def insert(self, job: Job) -> Job:
        with self._lock:
            if job.idempotency_key:
                existing = self.find_by_idempotency_key(job.idempotency_key)
                if existing is not None:
                    return existing
            self._conn.execute(
                f"INSERT INTO {self._table}(id,state,version,idempotency_key,data) VALUES (?,?,?,?,?)",
                (job.id, job.state.value, job.version, job.idempotency_key, json.dumps(job.to_dict())),
            )
            return job

    def get(self, job_id: str) -> Job:
        with self._lock:
            row = self._conn.execute(f"SELECT data FROM {self._table} WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise NotFound(job_id)
        return self._load(row)

    def find_by_idempotency_key(self, key: str) -> Job | None:
        with self._lock:
            row = self._conn.execute(f"SELECT data FROM {self._table} WHERE idempotency_key=?", (key,)).fetchone()
        return self._load(row) if row else None

    def list(self, state: JobState | None = None) -> list[Job]:
        with self._lock:
            if state is None:
                rows = self._conn.execute(f"SELECT data FROM {self._table}").fetchall()
            else:
                rows = self._conn.execute(f"SELECT data FROM {self._table} WHERE state=?", (state.value,)).fetchall()
        return [self._load(r) for r in rows]

    def compare_and_set(self, job: Job, expected_version: int) -> Job:
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE {self._table} SET state=?, version=?, data=? WHERE id=? AND version=?",
                (job.state.value, job.version, json.dumps(job.to_dict()), job.id, expected_version),
            )
            if cur.rowcount == 0:
                self.get(job.id)  # raises NotFound if missing
                raise VersionConflict(f"{job.id}: expected v{expected_version}")
            return job
