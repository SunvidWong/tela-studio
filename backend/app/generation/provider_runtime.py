"""Provider / model-route / usage runtime wiring the ``app.providers`` module.

Wiring decisions
----------------
* Providers: an injectable registry of ``ModelProvider`` objects. Only
  ``FakeProvider`` instances are registered by default; the API never performs
  real network calls unless a caller injects a real provider implementation.
* Routes: persisted in the module-owned ``gen_model_route`` table with
  ``version`` + ``expected_version`` optimistic locking. They convert to
  ``providers.routing.TaskRoute`` for ``ProviderRouter``.
* Usage: the providers module ledger (``provider_call_ledger`` via
  ``SqliteLedger``) is the authoritative ledger. ``sync_usage`` mirrors every
  ledger record into the core ``provider_call`` table (idempotent, keyed by
  ``call_id``) so the core contract table and the ledger stay consistent;
  ``GET /api/v1/usage`` aggregates from the ledger.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from datetime import datetime
from typing import Any

from app.core.db import Database
from app.core.errors import Error
from app.providers import autoregister
from app.providers.base import ModelProvider, Usage
from app.providers.fake import FakeProvider
from app.providers.ledger import Budget, Price, SqliteLedger
from app.providers.router import ProviderRouter
from app.providers.routing import Target, TaskRoute

from .schemas import RouteBody
from .store import now_iso
from .util import safe_error

MICRO = 1_000_000
TASK_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
logger = logging.getLogger("tela.providers")


def _created_at_sqlite(value: str | None) -> str:
    if not value:
        return now_iso()
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value[:19].replace("T", " ")


class ProviderRuntime:
    def __init__(
        self,
        database: Database,
        *,
        db_path: str | None = None,
        providers: Iterable[ModelProvider] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.db = database
        self.db_path = db_path or str(database.path)
        self.clock = clock
        self._providers: dict[str, ModelProvider] = {}
        self._ledger: SqliteLedger | None = None
        self._ledger_conn: sqlite3.Connection | None = None
        self._auto_registration: dict[str, Any] = {
            "enabled": True,
            "ran": False,
            "reason": None,
            "entries": [],
        }
        self._auto_registration_done = False
        self._auto_registration_lock = threading.Lock()
        if providers is None:
            self.register(
                FakeProvider("fake", ["fake-chat", "fake-vl"], local=True)
            )
        else:
            for provider in providers:
                self.register(provider)

    # -- registry --------------------------------------------------------
    def register(self, provider: ModelProvider) -> ModelProvider:
        provider_id = provider.provider_id
        if provider_id in self._providers:
            raise ValueError(f"provider already registered: {provider_id}")
        self._providers[provider_id] = provider
        return provider

    def provider(self, provider_id: str) -> ModelProvider:
        try:
            return self._providers[provider_id]
        except KeyError:
            raise Error("not_found", 404, provider=provider_id) from None

    def ids(self) -> list[str]:
        return sorted(self._providers)

    # -- startup auto-registration ---------------------------------------
    def auto_register(self, *, transport=None, force: bool = False) -> dict[str, Any]:
        """Probe env/config providers at startup and register reachable ones.

        Failures never raise: each attempt (success, skip or error) is stored
        in ``self._auto_registration`` and exposed by ``GET /providers``.
        Calling this again after a completed run is a no-op unless ``force``.
        """

        if self._auto_registration_done and not force:
            return self.registration_status()
        with self._auto_registration_lock:
            if self._auto_registration_done and not force:
                return self.registration_status()
            return self._auto_register_impl(transport=transport)

    def _auto_register_impl(self, *, transport=None) -> dict[str, Any]:
        started = time.monotonic()
        started_at = now_iso()
        raw_mode = os.getenv(autoregister.AUTOREGISTER_ENV)
        disabled = False
        if raw_mode is not None and raw_mode.strip():
            try:
                disabled = (
                    autoregister.parse_bool(
                        raw_mode, field=autoregister.AUTOREGISTER_ENV
                    )
                    is False
                )
            except Exception as exc:
                self._auto_registration = {
                    "enabled": True,
                    "ran": True,
                    "reason": None,
                    "started_at": started_at,
                    "finished_at": now_iso(),
                    "duration_ms": 0.0,
                    "entries": [
                        {
                            "id": "auto-register",
                            "kind": "config",
                            "source": f"env:{autoregister.AUTOREGISTER_ENV}",
                            "configured": True,
                            "registered": False,
                            "ok": False,
                            "models": [],
                            "error": str(exc),
                            "duration_ms": 0.0,
                            "checked_at": now_iso(),
                        }
                    ],
                }
                self._auto_registration_done = True
                return self.registration_status()
        if disabled:
            self._auto_registration = {
                "enabled": False,
                "ran": False,
                "reason": "disabled by TELA_PROVIDER_AUTOREGISTER",
                "started_at": started_at,
                "finished_at": now_iso(),
                "duration_ms": 0.0,
                "entries": [],
            }
            self._auto_registration_done = True
            return self.registration_status()
        entries: list[dict[str, Any]] = []
        try:
            plans = autoregister.discover_providers(transport=transport)
        except Exception as exc:  # pragma: no cover - discover is defensive
            logger.warning("provider auto-registration failed: %s", type(exc).__name__)
            plans = [
                (
                    {
                        "id": "auto-register",
                        "kind": "config",
                        "source": "env",
                        "configured": True,
                        "registered": False,
                        "ok": False,
                        "models": [],
                        "error": type(exc).__name__,
                        "duration_ms": 0.0,
                        "checked_at": now_iso(),
                    },
                    None,
                )
            ]
        for entry, provider in plans:
            item = dict(entry)
            if provider is None:
                item["registered"] = False
                entries.append(item)
                continue
            provider_id = provider.provider_id
            if provider_id in self._providers:
                item.update(
                    registered=False,
                    skipped=True,
                    reason="already_registered",
                )
                entries.append(item)
                continue
            try:
                self.register(provider)
            except Exception as exc:
                item.update(
                    registered=False,
                    ok=False,
                    error=type(exc).__name__,
                )
                entries.append(item)
                continue
            item["registered"] = True
            entries.append(item)
            logger.info(
                "auto-registered provider %s (%s models)",
                provider_id,
                len(item.get("models") or []),
            )
        if plans:
            self._auto_registration_done = True
        self._auto_registration = {
            "enabled": True,
            "ran": bool(plans),
            "reason": None if plans else "no provider config env",
            "started_at": started_at,
            "finished_at": now_iso(),
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
            "entries": entries,
        }
        return self.registration_status()

    def registration_status(self) -> dict[str, Any]:
        """Return a copy of the last auto-registration status."""

        status = dict(self._auto_registration)
        status["entries"] = [dict(item) for item in status.get("entries") or []]
        status.setdefault("enabled", True)
        status.setdefault("ran", False)
        status.setdefault("reason", None)
        status.setdefault("entries", [])
        return status

    def _describe(self, provider: ModelProvider) -> dict[str, Any]:
        models: list[str] = []
        ok = True
        error = None
        try:
            models = list(provider.list_models())
        except Exception as exc:
            ok = False
            error = safe_error(exc)
        doc = {
            "id": provider.provider_id,
            "kind": type(provider).__name__,
            "local": bool(getattr(provider, "local", False)),
            "enabled": True,
            "models": models,
            "ok": ok,
            "error": error,
        }
        return doc

    def list_providers(self) -> list[dict[str, Any]]:
        return [self._describe(self._providers[pid]) for pid in self.ids()]

    def describe_many(
        self,
        *,
        timeout: float = 2.0,
        workers: int = 4,
    ) -> list[dict[str, Any]]:
        """Describe providers with a total probe budget (health endpoint).

        Each provider's ``list_models()`` may perform a network probe with its
        own timeout.  This runs probes concurrently and returns once the total
        ``timeout`` budget expires; timed-out providers are reported with
        ``ok=False``, ``error="probe_timeout"`` and ``probe_timed_out=True``
        (the underlying probe thread is left to finish on its own).
        """

        ids = self.ids()
        if not ids:
            return []
        budget = max(0.05, float(timeout))
        deadline = time.monotonic() + budget
        executor = ThreadPoolExecutor(
            max_workers=max(1, min(int(workers), len(ids))),
            thread_name_prefix="tela-provider-health",
        )
        futures = {
            executor.submit(self._describe, self._providers[pid]): pid for pid in ids
        }
        results: dict[str, dict[str, Any]] = {}
        try:
            for future, pid in futures.items():
                remaining = max(0.0, deadline - time.monotonic())
                provider = self._providers[pid]
                try:
                    results[pid] = future.result(timeout=remaining)
                except FuturesTimeoutError:
                    results[pid] = {
                        "id": pid,
                        "kind": type(provider).__name__,
                        "local": bool(getattr(provider, "local", False)),
                        "enabled": True,
                        "models": list(getattr(provider, "models", []) or []),
                        "ok": False,
                        "error": "probe_timeout",
                        "probe_timed_out": True,
                    }
                except Exception as exc:  # pragma: no cover - _describe is defensive
                    results[pid] = {
                        "id": pid,
                        "kind": type(provider).__name__,
                        "local": bool(getattr(provider, "local", False)),
                        "enabled": True,
                        "models": list(getattr(provider, "models", []) or []),
                        "ok": False,
                        "error": safe_error(exc),
                    }
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        return [results[pid] for pid in ids if pid in results]

    def list_models(self, provider_id: str) -> dict[str, Any]:
        provider = self.provider(provider_id)
        try:
            models = list(provider.list_models())
            return {
                "provider": provider_id,
                "ok": True,
                "models": models,
                "count": len(models),
                "error": None,
            }
        except Exception as exc:
            return {
                "provider": provider_id,
                "ok": False,
                "models": [],
                "count": 0,
                "error": safe_error(exc),
            }

    def test_provider(self, provider_id: str) -> dict[str, Any]:
        provider = self.provider(provider_id)
        started = time.monotonic()
        try:
            ok = bool(provider.test_connection())
            error = None
        except Exception as exc:
            ok = False
            error = safe_error(exc)
        latency_ms = round((time.monotonic() - started) * 1000, 3)
        return {
            "provider": provider_id,
            "ok": ok,
            "latency_ms": latency_ms,
            "error": error,
            "tested_at": self.clock(),
        }

    # -- ledger ----------------------------------------------------------
    @property
    def ledger(self) -> SqliteLedger:
        if self._ledger is None:
            conn = sqlite3.connect(
                self.db_path, check_same_thread=False, isolation_level=None
            )
            conn.execute("PRAGMA busy_timeout=5000")
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:  # pragma: no cover - another writer is busy
                pass
            self._ledger_conn = conn
            self._ledger = SqliteLedger(conn)
        return self._ledger

    def close(self) -> None:
        if self._ledger_conn is not None:
            self._ledger_conn.close()
            self._ledger_conn = None
            self._ledger = None

    def annotate_call(
        self, call_id: str, task: str, series_id: str | None = None
    ) -> None:
        with self.db.write() as db:
            db.execute(
                """INSERT INTO gen_usage_meta(call_id,task,series_id) VALUES(?,?,?)
                ON CONFLICT(call_id) DO UPDATE SET task=excluded.task,
                series_id=COALESCE(excluded.series_id, gen_usage_meta.series_id)""",
                (call_id, task, series_id),
            )

    def record_call(
        self,
        *,
        task: str,
        provider: str,
        model: str,
        episode: str,
        usage: Usage | None = None,
        cost_microcredits: int = 0,
        data_types: Iterable[str] = ("text",),
        content_hash: str = "",
        request_id: str | None = None,
        model_snapshot: str | None = None,
        latency_ms: int = 0,
        status: str = "ok",
        budget: Budget = Budget(),
        series_id: str | None = None,
        estimate: Usage | None = None,
    ) -> str:
        """Record a settled provider call in the ledger + core provider_call mirror."""
        usage = usage or Usage(calls=1)
        call_id = self.ledger.preauthorize(
            episode=episode,
            provider=provider,
            model=model,
            estimated_cost=cost_microcredits,
            budget=budget,
            estimate=estimate or usage,
            data_types_sent=tuple(sorted(set(data_types))),
            content_hash=content_hash,
        )
        self.ledger.settle(
            call_id,
            cost_microcredits,
            status=status,
            usage=usage,
            model_snapshot=model_snapshot or model,
            request_id=request_id,
            latency_ms=latency_ms,
        )
        self.annotate_call(call_id, task, series_id)
        return call_id

    # -- routes ----------------------------------------------------------
    @staticmethod
    def _route_dict(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "task": row["task"],
            "targets": json.loads(row["targets_json"]),
            "local_only": bool(row["local_only"]),
            "budget": json.loads(row["budget_json"])
            if row["budget_json"]
            else {"per_episode": None, "per_day": None, "per_call": None},
            "timeout": row["timeout"],
            "version": row["version"],
            "updated_by": row["updated_by"],
            "updated_at": row["updated_at"],
        }

    def list_routes(self) -> list[dict[str, Any]]:
        with self.db.connect() as db:
            rows = db.execute(
                "SELECT * FROM gen_model_route ORDER BY task"
            ).fetchall()
        return [self._route_dict(dict(r)) for r in rows]

    def get_route(self, task: str) -> dict[str, Any]:
        with self.db.connect() as db:
            row = db.execute(
                "SELECT * FROM gen_model_route WHERE task=?", (task,)
            ).fetchone()
        if row is None:
            raise Error("not_found", 404, task=task)
        return self._route_dict(dict(row))

    def _route_values(self, body: RouteBody) -> tuple[str, int, str | None, float | None]:
        targets = [t.model_dump(mode="json") for t in body.targets]
        budget = body.budget.model_dump(mode="json")
        return (
            json.dumps(targets),
            int(body.local_only),
            json.dumps(budget),
            body.timeout,
        )

    def save_route(
        self,
        task: str,
        body: RouteBody,
        *,
        agent: str,
        create: bool,
        allow_create: bool,
    ) -> dict[str, Any]:
        """Versioned upsert with optimistic locking.

        ``POST /model-routes/{task}`` (``create=True, allow_create=True``):
        creates version 1 (expected_version must be 0/None) or updates when the
        expected_version matches. ``PATCH /model-routes`` (``create=False``)
        only updates an existing route.
        """
        if not TASK_PATTERN.match(task):
            raise Error("invalid_input", 422, task=task)
        targets_json, local_only, budget_json, timeout = self._route_values(body)
        with self.db.write() as db:
            row = db.execute(
                "SELECT * FROM gen_model_route WHERE task=?", (task,)
            ).fetchone()
            if row is None:
                if not allow_create:
                    raise Error("not_found", 404, task=task)
                if body.expected_version not in (None, 0):
                    raise Error("stale_version", 409, current_version=0)
                version = 1
                db.execute(
                    """INSERT INTO gen_model_route(task,targets_json,local_only,budget_json,
                    timeout,version,updated_by,updated_at) VALUES(?,?,?,?,?,?,?,?)""",
                    (task, targets_json, local_only, budget_json, timeout, version, agent, now_iso()),
                )
            else:
                current = row["version"]
                if body.expected_version is None:
                    raise Error("expected_version_required", 422, current_version=current)
                if current != body.expected_version:
                    raise Error("stale_version", 409, current_version=current)
                version = current + 1
                db.execute(
                    """UPDATE gen_model_route SET targets_json=?,local_only=?,budget_json=?,
                    timeout=?,version=?,updated_by=?,updated_at=? WHERE task=?""",
                    (targets_json, local_only, budget_json, timeout, version, agent, now_iso(), task),
                )
            saved = db.execute(
                "SELECT * FROM gen_model_route WHERE task=?", (task,)
            ).fetchone()
        return self._route_dict(dict(saved))

    def routes_map(self) -> dict[str, TaskRoute]:
        routes: dict[str, TaskRoute] = {}
        for route in self.list_routes():
            targets = tuple(
                Target(
                    provider=t["provider"],
                    model=t["model"],
                    snapshot=t.get("snapshot"),
                    price=Price(**t["price"]) if t.get("price") else None,
                )
                for t in route["targets"]
            )
            budget_doc = route.get("budget") or {}
            budget = Budget(
                per_episode=budget_doc.get("per_episode"),
                per_day=budget_doc.get("per_day"),
                per_call=budget_doc.get("per_call"),
            )
            routes[route["task"]] = TaskRoute(
                targets=targets,
                local_only=route["local_only"],
                budget=budget,
                timeout=route["timeout"],
            )
        return routes

    def build_router(self, event_sink=None) -> ProviderRouter:
        return ProviderRouter(
            dict(self._providers), self.routes_map(), self.ledger, event_sink=event_sink
        )

    # -- usage -----------------------------------------------------------
    def sync_usage(self) -> int:
        """Mirror ledger rows into core ``provider_call`` (idempotent)."""
        records = self.ledger.records()
        if not records:
            return 0
        inserted = 0
        with self.db.write() as db:
            meta = {
                r["call_id"]: dict(r)
                for r in db.execute("SELECT * FROM gen_usage_meta").fetchall()
            }
            for rec in records:
                annotation = meta.get(rec["call_id"], {})
                cost_micro = (
                    rec["actual_cost"]
                    if rec["actual_cost"] is not None
                    else rec["estimated_cost"]
                ) or 0
                cur = db.execute(
                    """INSERT OR IGNORE INTO provider_call(id,provider,model,request_id,
                    series_id,task,content_hash,data_types_json,cost,status,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        rec["call_id"],
                        rec["provider"],
                        rec["model"],
                        rec["request_id"],
                        annotation.get("series_id"),
                        annotation.get("task") or "unknown",
                        rec["content_hash"],
                        rec["data_types_sent"],
                        cost_micro / MICRO,
                        rec["status"],
                        _created_at_sqlite(rec["created_at"]),
                    ),
                )
                inserted += cur.rowcount
        return inserted

    def usage(
        self,
        *,
        provider: str | None = None,
        task: str | None = None,
        episode: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        mirrored = self.sync_usage()
        records = self.ledger.records()
        with self.db.connect() as db:
            meta = {
                r["call_id"]: dict(r)
                for r in db.execute("SELECT * FROM gen_usage_meta").fetchall()
            }
        items: list[dict[str, Any]] = []
        totals = {
            "records": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "seconds": 0,
            "cost_microcredits": 0,
            "settled_records": 0,
            "pending_records": 0,
        }
        for rec in records:
            annotation = meta.get(rec["call_id"], {})
            task_name = annotation.get("task") or "unknown"
            if provider and rec["provider"] != provider:
                continue
            if task and task_name != task:
                continue
            if episode and rec["episode"] != episode:
                continue
            if status and rec["status"] != status:
                continue
            usage_doc = json.loads(rec["usage"]) if rec["usage"] else None
            estimate_doc = json.loads(rec["estimate"]) if rec["estimate"] else None
            cost_micro = (
                rec["actual_cost"]
                if rec["actual_cost"] is not None
                else rec["estimated_cost"]
            ) or 0
            items.append(
                {
                    "call_id": rec["call_id"],
                    "task": task_name,
                    "provider": rec["provider"],
                    "model": rec["model"],
                    "model_snapshot": rec["model_snapshot"],
                    "request_id": rec["request_id"],
                    "episode": rec["episode"],
                    "series_id": annotation.get("series_id"),
                    "day": rec["day"],
                    "status": rec["status"],
                    "usage": usage_doc,
                    "estimate": estimate_doc,
                    "estimated_cost_microcredits": rec["estimated_cost"],
                    "actual_cost_microcredits": rec["actual_cost"],
                    "cost_microcredits": cost_micro,
                    "cost": cost_micro / MICRO,
                    "data_types": json.loads(rec["data_types_sent"] or "[]"),
                    "content_hash": rec["content_hash"],
                    "latency_ms": rec["latency_ms"],
                    "created_at": rec["created_at"],
                }
            )
            totals["records"] += 1
            totals["cost_microcredits"] += cost_micro
            if usage_doc:
                totals["input_tokens"] += usage_doc.get("input_tokens", 0)
                totals["output_tokens"] += usage_doc.get("output_tokens", 0)
                totals["seconds"] += usage_doc.get("seconds", 0)
            if rec["status"] in ("reserved", "pending"):
                totals["pending_records"] += 1
            else:
                totals["settled_records"] += 1
        return {
            "source": "provider_call_ledger",
            "mirrored_table": "provider_call",
            "mirrored": mirrored,
            "filters": {
                "provider": provider,
                "task": task,
                "episode": episode,
                "status": status,
            },
            "count": len(items),
            "totals": totals,
            "items": items,
        }
