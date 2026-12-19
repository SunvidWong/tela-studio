"""Integer microcredits. Supply a dedicated connection; UTC days, global daily cap."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import Protocol
from uuid import uuid4

from .base import BudgetExceeded, ProviderError, Usage


def hash_payload(payload, frames=()):
    encoded = json.dumps(
        [payload, [hashlib.sha256(x).hexdigest() for x in frames]],
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class Budget:
    per_episode: int | None = None
    per_day: int | None = None
    per_call: int | None = None


def check_amount(amount):
    if type(amount) is not int or amount < 0:
        raise ValueError("expected nonnegative integer microcredits")


@dataclass(frozen=True)
class Price:
    """Rates per input token, output token, second and invocation respectively."""

    input_token: int = 0
    output_token: int = 0
    second: int = 0
    call: int = 0

    def cost(self, u: Usage):
        for rate in vars(self).values():
            check_amount(rate)
        return (
            self.input_token * u.input_tokens
            + self.output_token * u.output_tokens
            + self.second * u.seconds
            + self.call * u.calls
        )


class ProviderCallLedger(Protocol):
    def preauthorize(
        self,
        *,
        episode: str,
        provider: str,
        model: str,
        estimated_cost: int,
        budget: Budget,
        estimate: Usage,
        data_types_sent: tuple[str, ...],
        content_hash: str,
    ) -> str: ...
    def settle(
        self,
        call_id: str,
        actual_cost: int | None,
        *,
        status: str,
        usage: Usage,
        model_snapshot: str | None,
        request_id: str | None,
        latency_ms: int,
    ) -> None: ...
    def usage(self, *, episode: str | None = None, day: str | None = None) -> int: ...


class SqliteLedger:
    def __init__(self, connection: sqlite3.Connection):
        self.db = connection
        self.lock = RLock()
        self.db.execute("""CREATE TABLE IF NOT EXISTS provider_call_ledger(
            call_id TEXT PRIMARY KEY, episode TEXT NOT NULL, day TEXT NOT NULL,
            created_at TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
            estimated_cost INTEGER NOT NULL, estimate TEXT NOT NULL,
            data_types_sent TEXT NOT NULL, content_hash TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'reserved',actual_cost INTEGER,
            usage TEXT,model_snapshot TEXT,request_id TEXT,latency_ms INTEGER)""")

    @contextmanager
    def _write(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def usage(self, *, episode=None, day=None):
        """Settled costs plus outstanding holds."""
        with self.lock:
            return self.db.execute(
                """SELECT COALESCE(SUM(COALESCE(actual_cost,estimated_cost)),0)
                FROM provider_call_ledger WHERE (? IS NULL OR episode=?) AND (? IS NULL OR day=?)""",
                (episode, episode, day, day),
            ).fetchone()[0]

    def preauthorize(
        self,
        *,
        episode,
        provider,
        model,
        estimated_cost,
        budget=Budget(),
        estimate=Usage(),
        data_types_sent=(),
        content_hash="",
    ):
        check_amount(estimated_cost)
        if not episode:
            raise ValueError("episode required")
        call_id = uuid4().hex
        with self._write():
            now = datetime.now(UTC)
            day = now.date().isoformat()
            for limit, filters in [
                (budget.per_call, None),
                (budget.per_episode, {"episode": episode}),
                (budget.per_day, {"day": day}),
            ]:
                if limit is not None:
                    check_amount(limit)
                    if (
                        estimated_cost + (self.usage(**filters) if filters else 0)
                        > limit
                    ):
                        raise BudgetExceeded("cost limit exceeded")
            self.db.execute(
                """INSERT INTO provider_call_ledger
                (call_id,episode,day,created_at,provider,model,estimated_cost,estimate,data_types_sent,content_hash)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    call_id,
                    episode,
                    day,
                    now.isoformat(),
                    provider,
                    model,
                    estimated_cost,
                    json.dumps(asdict(estimate)),
                    json.dumps(data_types_sent),
                    content_hash,
                ),
            )
        return call_id

    def settle(
        self,
        call_id,
        actual_cost,
        *,
        status="ok",
        usage=Usage(),
        model_snapshot=None,
        request_id=None,
        latency_ms=0,
    ):
        if actual_cost is None:
            if status != "pending":
                raise ValueError("missing settlement")
        else:
            check_amount(actual_cost)
        with self._write():
            result = self.db.execute(
                """UPDATE provider_call_ledger SET actual_cost=?,status=?,usage=?,
                model_snapshot=?,request_id=?,latency_ms=? WHERE call_id=? AND actual_cost IS NULL""",
                (
                    actual_cost,
                    status,
                    json.dumps(asdict(usage)),
                    model_snapshot,
                    request_id,
                    latency_ms,
                    call_id,
                ),
            )
            if result.rowcount != 1:
                raise ProviderError("unknown or settled reservation")

    def records(self):
        with self.lock:
            rows = self.db.execute("SELECT * FROM provider_call_ledger ORDER BY rowid")
            names = [col[0] for col in rows.description]
            return [dict(zip(names, row, strict=False)) for row in rows]


class InMemoryLedger(SqliteLedger):
    def __init__(self):
        super().__init__(sqlite3.connect(":memory:", check_same_thread=False))
