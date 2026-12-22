"""Daily operations report generation, persistence and webhook push.

The report summarizes one UTC day of activity:

* renders / jobs / reviews (QA) / deliveries / failures
* live disk usage, GPU metrics, active GPU leases and backup receipts

Endpoints:

* ``GET  /api/v1/system/reports/daily?day=YYYY-MM-DD`` — returns the stored
  report or lazily builds a live summary (read scope; never writes).
* ``POST /api/v1/system/reports:daily`` — admin-only; rebuilds, persists and
  optionally pushes the report via the legacy env webhook and managed
  ``report.daily`` subscriptions.

Scheduled entry point::

    python -m app.library.reports --data-root <data_root> --day <YYYY-MM-DD> --push

The entry point is side-effect free besides the report row and the webhook
push; it never talks to the gpu-host host or modifies datasets.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..core.config import Settings, load_settings
from ..core.db import Database
from ..core.errors import Error
from ..delivery.webhook import (
    dispatch_webhook,
    new_event_id,
    now_iso,
)
from . import ops, repository

LOGGER = logging.getLogger("tela.reports")
REPORT_SCHEMA = "tela.ops.daily_report.v1"
PAYLOAD_SCHEMA = "tela.webhook.daily_report.v1"
REPORT_EVENT = "report.daily"
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_FAILURE_ITEMS = 50
MAX_DELIVERY_ITEMS = 20


def today_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def validate_day(day: str | None) -> str:
    if day is None or (isinstance(day, str) and not day.strip()):
        return today_utc()
    if not isinstance(day, str) or not DAY_RE.fullmatch(day.strip()):
        raise Error("invalid_day", 422, day=day)
    text = day.strip()
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise Error("invalid_day", 422, day=day) from exc
    return parsed.strftime("%Y-%m-%d")


def _window(day: str) -> dict[str, str]:
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC)
    end = start + timedelta(days=1)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return {"start": start.strftime(fmt), "end": end.strftime(fmt)}


def report_id_for_day(day: str) -> str:
    return "dr_" + day.replace("-", "")


def _columns(db, table: str) -> set[str]:
    return repository.table_columns(db, table)


def _count(db, table: str, where: str, params: tuple[Any, ...]) -> int:
    if not repository.table_exists(db, table):
        return 0
    try:
        row = db.execute(
            f"SELECT COUNT(*) AS c FROM {table} WHERE {where}", params
        ).fetchone()
    except Exception:
        return 0
    return int(row["c"] if isinstance(row, dict) or hasattr(row, "keys") else row[0])


def _group(
    db,
    table: str,
    column: str,
    where: str,
    params: tuple[Any, ...],
) -> dict[str, int]:
    if not repository.table_exists(db, table):
        return {}
    columns = _columns(db, table)
    if column not in columns:
        return {}
    try:
        rows = db.execute(
            f"SELECT COALESCE({column}, 'unknown') AS k, COUNT(*) AS c "
            f"FROM {table} WHERE {where} GROUP BY COALESCE({column}, 'unknown')",
            params,
        ).fetchall()
    except Exception:
        return {}
    result: dict[str, int] = {}
    for row in rows:
        result[str(row["k"])] = int(row["c"])
    return dict(sorted(result.items()))


def _day_expr(columns: set[str], preferred: str, fallback: str | None = None) -> str | None:
    if preferred in columns:
        if fallback and fallback in columns:
            return f"COALESCE({preferred}, {fallback})"
        return preferred
    if fallback and fallback in columns:
        return fallback
    return None


def _renders_summary(db, day: str) -> dict[str, Any]:
    if repository.table_exists(db, "gen_render"):
        columns = _columns(db, "gen_render")
        by_day = "date(created_at) = ?" if "created_at" in columns else "1=0"
        finished_day = "date(finished_at) = ?" if "finished_at" in columns else "1=0"
        total = _count(db, "gen_render", by_day, (day,))
        succeeded = _count(
            db,
            "gen_render",
            f"{finished_day} AND status='succeeded'",
            (day,),
        )
        failed = _count(
            db,
            "gen_render",
            f"{finished_day} AND status='failed'",
            (day,),
        )
        cancelled = _count(
            db,
            "gen_render",
            f"{finished_day} AND status='cancelled'",
            (day,),
        )
        return {
            "source": "gen_render",
            "total": total,
            "by_status": _group(db, "gen_render", "status", by_day, (day,)),
            "by_type": _group(db, "gen_render", "type", by_day, (day,)),
            "succeeded_today": succeeded,
            "failed_today": failed,
            "cancelled_today": cancelled,
        }
    if repository.table_exists(db, "render"):
        return {
            "source": "render",
            "total": 0,
            "by_status": {},
            "by_type": {},
            "succeeded_today": 0,
            "failed_today": 0,
            "cancelled_today": 0,
            "note": "core render table has no created_at; per-day counts unavailable",
        }
    return {
        "source": "none",
        "total": 0,
        "by_status": {},
        "by_type": {},
        "succeeded_today": 0,
        "failed_today": 0,
        "cancelled_today": 0,
    }


def _jobs_summary(db, day: str) -> dict[str, Any]:
    if not repository.table_exists(db, "job"):
        return {
            "source": "none",
            "total": 0,
            "by_status": {},
            "by_type": {},
            "succeeded_today": 0,
            "failed_today": 0,
            "cancelled_today": 0,
            "backlog": 0,
        }
    columns = _columns(db, "job")
    created_day = "date(created_at) = ?" if "created_at" in columns else "1=0"
    finished_day = "date(finished_at) = ?" if "finished_at" in columns else "1=0"
    backlog = _count(db, "job", "status IN ('queued','running')", ())
    return {
        "source": "job",
        "total": _count(db, "job", created_day, (day,)),
        "by_status": _group(db, "job", "status", created_day, (day,)),
        "by_type": _group(db, "job", "type", created_day, (day,)),
        "succeeded_today": _count(
            db, "job", f"{finished_day} AND status='succeeded'", (day,)
        ),
        "failed_today": _count(
            db,
            "job",
            f"{finished_day} AND status IN ('failed','parked')",
            (day,),
        ),
        "cancelled_today": _count(
            db, "job", f"{finished_day} AND status='cancelled'", (day,)
        ),
        "backlog": backlog,
    }


def _qa_summary(db, day: str) -> dict[str, Any]:
    if not repository.table_exists(db, "review"):
        return {
            "source": "none",
            "total": 0,
            "by_gate": {},
            "by_status": {},
            "by_verdict": {},
            "decided_today": 0,
            "failed_today": 0,
            "pending_current": 0,
            "shadow_current": 0,
        }
    columns = _columns(db, "review")
    created_day = "date(created_at) = ?" if "created_at" in columns else "1=0"
    status_expr = (
        "status"
        if "status" in columns
        else "CASE WHEN verdict IS NULL THEN 'pending' ELSE 'decided' END"
    )
    try:
        by_status = {
            str(row["k"]): int(row["c"])
            for row in db.execute(
                f"SELECT COALESCE({status_expr}, 'pending') AS k, COUNT(*) AS c "
                f"FROM review WHERE {created_day} GROUP BY COALESCE({status_expr}, 'pending')",
                (day,),
            ).fetchall()
        }
    except Exception:
        by_status = {}
    decided_col = _day_expr(columns, "updated_at", "created_at")
    decided_where = (
        f"date({decided_col}) = ? AND {status_expr}='decided'"
        if decided_col
        else "1=0"
    )
    failed_where = (
        f"date({decided_col}) = ? AND verdict='fail'" if decided_col else "1=0"
    )
    if "status" in columns:
        pending_where = "status='pending'"
    else:
        pending_where = "verdict IS NULL"
    shadow_where = (
        "mode='vlm_shadow' OR status='shadow'"
        if {"mode", "status"} <= columns
        else ("mode='vlm_shadow'" if "mode" in columns else "1=0")
    )
    return {
        "source": "review",
        "total": _count(db, "review", created_day, (day,)),
        "by_gate": _group(db, "review", "gate", created_day, (day,)),
        "by_status": dict(sorted(by_status.items())),
        "by_verdict": _group(
            db,
            "review",
            "verdict",
            created_day,
            (day,),
        ),
        "decided_today": _count(db, "review", decided_where, (day,)),
        "failed_today": _count(db, "review", failed_where, (day,)),
        "pending_current": _count(db, "review", pending_where, ()),
        "shadow_current": _count(db, "review", shadow_where, ()),
    }


def _deliveries_summary(db, day: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "source": "delivery_receipt" if repository.table_exists(db, "delivery_receipt") else "none",
        "total": 0,
        "episodes": 0,
        "items": [],
        "artifacts_today": 0,
        "artifacts_by_kind": {},
    }
    if repository.table_exists(db, "delivery_receipt"):
        columns = _columns(db, "delivery_receipt")
        where = "date(created_at) = ?" if "created_at" in columns else "1=0"
        result["total"] = _count(db, "delivery_receipt", where, (day,))
        if "created_at" in columns:
            try:
                rows = db.execute(
                    """SELECT id, episode_id, cut_id, cut_version, version,
                              created_by, created_at
                       FROM delivery_receipt WHERE date(created_at) = ?
                       ORDER BY created_at DESC, id DESC LIMIT ?""",
                    (day, MAX_DELIVERY_ITEMS),
                ).fetchall()
                result["items"] = [dict(row) for row in rows]
                episodes = db.execute(
                    "SELECT COUNT(DISTINCT episode_id) AS c FROM delivery_receipt "
                    "WHERE date(created_at) = ?",
                    (day,),
                ).fetchone()
                result["episodes"] = int(episodes["c"] or 0)
            except Exception:
                result["items"] = []
    if repository.table_exists(db, "delivery_artifact"):
        columns = _columns(db, "delivery_artifact")
        where = "date(created_at) = ?" if "created_at" in columns else "1=0"
        result["artifacts_today"] = _count(db, "delivery_artifact", where, (day,))
        result["artifacts_by_kind"] = _group(
            db, "delivery_artifact", "kind", where, (day,)
        )
    return result


def _failures_summary(db, day: str) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    by_kind = {"jobs": 0, "renders": 0, "reviews": 0}
    if repository.table_exists(db, "job"):
        columns = _columns(db, "job")
        if {"status", "finished_at"} <= columns:
            try:
                rows = db.execute(
                    """SELECT id, series_id, type, target, status, error, finished_at
                       FROM job
                       WHERE date(finished_at) = ? AND status IN ('failed','parked')
                       ORDER BY finished_at DESC, id DESC LIMIT ?""",
                    (day, MAX_FAILURE_ITEMS),
                ).fetchall()
                for row in rows:
                    by_kind["jobs"] += 1
                    items.append(
                        {
                            "kind": "job",
                            "id": row["id"],
                            "status": row["status"],
                            "error": row["error"],
                            "at": row["finished_at"],
                            "type": row["type"],
                            "target": row["target"],
                            "series_id": row["series_id"],
                        }
                    )
            except Exception:
                pass
    if repository.table_exists(db, "gen_render"):
        columns = _columns(db, "gen_render")
        if {"status", "finished_at"} <= columns:
            try:
                rows = db.execute(
                    """SELECT id, shot_id, series_id, type, status, error, finished_at
                       FROM gen_render
                       WHERE date(finished_at) = ? AND status = 'failed'
                       ORDER BY finished_at DESC, id DESC LIMIT ?""",
                    (day, MAX_FAILURE_ITEMS),
                ).fetchall()
                for row in rows:
                    by_kind["renders"] += 1
                    items.append(
                        {
                            "kind": "render",
                            "id": row["id"],
                            "status": row["status"],
                            "error": row["error"],
                            "at": row["finished_at"],
                            "type": row["type"],
                            "shot_id": row["shot_id"],
                            "series_id": row["series_id"],
                        }
                    )
            except Exception:
                pass
    if repository.table_exists(db, "review"):
        columns = _columns(db, "review")
        decided_col = _day_expr(columns, "updated_at", "created_at")
        if decided_col:
            try:
                rows = db.execute(
                    f"""SELECT id, subject_type, subject_id, gate, reviewer,
                               reason, {decided_col} AS at
                        FROM review
                        WHERE date({decided_col}) = ? AND verdict = 'fail'
                        ORDER BY at DESC, id DESC LIMIT ?""",
                    (day, MAX_FAILURE_ITEMS),
                ).fetchall()
                for row in rows:
                    by_kind["reviews"] += 1
                    items.append(
                        {
                            "kind": "review",
                            "id": row["id"],
                            "status": "fail",
                            "error": row["reason"],
                            "at": row["at"],
                            "gate": row["gate"],
                            "subject_type": row["subject_type"],
                            "subject_id": row["subject_id"],
                            "reviewer": row["reviewer"],
                        }
                    )
            except Exception:
                pass
    items.sort(key=lambda item: str(item.get("at") or ""), reverse=True)
    return {
        "total": len(items),
        "by_kind": by_kind,
        "items": items[:MAX_FAILURE_ITEMS],
    }


def _disk_summary(data_root: Path | str, state) -> dict[str, Any]:
    try:
        result = ops.disk_usage(data_root, state=state)
        return {"available": True, **result}
    except Error as exc:
        return {
            "available": False,
            "status": "unknown",
            "error": exc.code,
            "detail": dict(exc.details or {}),
            "checked_at": now_iso(),
        }
    except Exception as exc:
        return {
            "available": False,
            "status": "unknown",
            "error": type(exc).__name__,
            "checked_at": now_iso(),
        }


def _backups_summary(data_root: Path | str) -> dict[str, Any]:
    status = ops.backups_status(data_root)
    backups = status.get("backups") or []
    latest = None
    if backups:
        first = backups[0]
        latest = {
            key: first.get(key)
            for key in ("name", "path", "size_bytes", "modified_at")
        }
    return {
        "status": status.get("status"),
        "count": status.get("count"),
        "latest": latest,
        "recent": [
            item.get("name") for item in backups[:5] if isinstance(item, dict)
        ],
        "checked_at": status.get("checked_at"),
    }


def _gpu_leases_summary(db) -> dict[str, Any]:
    try:
        snapshot = ops.gpu_leases(db, limit=1)
        return {
            "active_count": snapshot.get("active_count", 0),
            "counts": snapshot.get("counts", {}),
            "total": snapshot.get("total", 0),
            "checked_at": snapshot.get("checked_at"),
        }
    except Exception as exc:
        return {
            "active_count": 0,
            "counts": {},
            "total": 0,
            "error": type(exc).__name__,
            "checked_at": now_iso(),
        }


def build_daily_summary(
    db,
    data_root: Path | str,
    state=None,
    *,
    day: str | None = None,
    trigger: str = "manual",
    generated_by: str | None = None,
) -> dict[str, Any]:
    selected_day = validate_day(day)
    stamp = now_iso()
    return {
        "schema": REPORT_SCHEMA,
        "id": report_id_for_day(selected_day),
        "day": selected_day,
        "generated_at": stamp,
        "trigger": trigger,
        "generated_by": generated_by,
        "timezone": "UTC",
        "window": _window(selected_day),
        "renders": _renders_summary(db, selected_day),
        "jobs": _jobs_summary(db, selected_day),
        "qa": _qa_summary(db, selected_day),
        "deliveries": _deliveries_summary(db, selected_day),
        "failures": _failures_summary(db, selected_day),
        "disk": _disk_summary(data_root, state),
        "gpu": ops.gpu_metrics(state=state),
        "gpu_leases": _gpu_leases_summary(db),
        "backups": _backups_summary(data_root),
    }


def _report_summary_json(summary: dict[str, Any]) -> str:
    clean = {
        key: value
        for key, value in summary.items()
        if key not in ("cached", "stored", "revision", "webhook")
    }
    return json.dumps(clean, ensure_ascii=False, sort_keys=True, default=str)


def upsert_daily_report(
    db,
    summary: dict[str, Any],
    *,
    trigger: str,
    generated_by: str | None,
) -> int:
    day = summary["day"]
    existing = None
    if repository.table_exists(db, "ops_daily_report"):
        existing = db.execute(
            "SELECT revision FROM ops_daily_report WHERE day=?", (day,)
        ).fetchone()
    revision = int(existing["revision"] or 0) + 1 if existing is not None else 1
    stamp = summary.get("generated_at") or now_iso()
    db.execute(
        """INSERT INTO ops_daily_report(
               day,report_id,generated_at,trigger,generated_by,revision,
               summary_json,webhook_receipt_json,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?)
           ON CONFLICT(day) DO UPDATE SET
               report_id=excluded.report_id,
               generated_at=excluded.generated_at,
               trigger=excluded.trigger,
               generated_by=excluded.generated_by,
               revision=excluded.revision,
               summary_json=excluded.summary_json,
               webhook_receipt_json=NULL,
               updated_at=excluded.updated_at""",
        (
            day,
            report_id_for_day(day),
            stamp,
            trigger,
            generated_by,
            revision,
            _report_summary_json(summary),
            None,
            stamp,
        ),
    )
    return revision


def update_report_webhook_receipt(database, day: str, receipt: dict[str, Any]) -> None:
    with database.write() as db:
        db.execute(
            "UPDATE ops_daily_report SET webhook_receipt_json=?, updated_at=? WHERE day=?",
            (
                json.dumps(receipt, ensure_ascii=False, sort_keys=True, default=str),
                now_iso(),
                day,
            ),
        )


def get_stored_report(db, day: str) -> dict[str, Any] | None:
    if not repository.table_exists(db, "ops_daily_report"):
        return None
    row = db.execute(
        "SELECT * FROM ops_daily_report WHERE day=?", (day,)
    ).fetchone()
    if row is None:
        return None
    try:
        summary = json.loads(row["summary_json"] or "{}")
    except (TypeError, ValueError):
        summary = {}
    if not isinstance(summary, dict):
        summary = {}
    response = dict(summary)
    response["day"] = row["day"]
    response["id"] = row["report_id"]
    response["generated_at"] = row["generated_at"]
    response["trigger"] = row["trigger"]
    response["generated_by"] = row["generated_by"]
    response["revision"] = int(row["revision"] or 0)
    response["stored"] = True
    response["cached"] = True
    try:
        webhook = (
            json.loads(row["webhook_receipt_json"])
            if row["webhook_receipt_json"]
            else None
        )
    except (TypeError, ValueError):
        webhook = None
    response["webhook"] = webhook
    return response


def get_daily_report(
    database,
    data_root: Path | str,
    state=None,
    *,
    day: str | None = None,
    refresh: bool = False,
    generated_by: str | None = None,
) -> dict[str, Any]:
    selected_day = validate_day(day)
    if not refresh:
        with database.connect() as db:
            stored = get_stored_report(db, selected_day)
        if stored is not None:
            return stored
    with database.connect() as db:
        summary = build_daily_summary(
            db,
            data_root,
            state,
            day=selected_day,
            trigger="refresh" if refresh else "lazy",
            generated_by=generated_by,
        )
    summary.update(
        {"revision": 0, "stored": False, "cached": False, "webhook": None}
    )
    return summary


def build_daily_report_payload(report: dict[str, Any]) -> dict[str, Any]:
    wire = {
        key: value
        for key, value in report.items()
        if key not in ("cached", "stored", "webhook")
    }
    return {
        "schema": PAYLOAD_SCHEMA,
        "event": REPORT_EVENT,
        "id": report.get("id") or new_event_id(),
        "webhook_event_id": new_event_id(),
        "timestamp": now_iso(),
        "day": report.get("day"),
        "report": wire,
    }


def push_daily_report(
    settings: Settings | None,
    database,
    report: dict[str, Any],
    *,
    transport=None,
    sleeper=time.sleep,
    logger: logging.Logger | None = None,
    resolver=None,
) -> dict[str, Any]:
    from ..delivery.webhook_subscriptions import dispatch_managed_event

    payload = build_daily_report_payload(report)
    legacy_receipt = dispatch_webhook(
        settings,
        REPORT_EVENT,
        payload,
        transport=transport,
        sleeper=sleeper,
        logger=logger,
        resolver=resolver,
    )
    managed = dispatch_managed_event(
        settings,
        database,
        REPORT_EVENT,
        payload,
        transport=transport,
        sleeper=sleeper,
        logger=logger,
        resolver=resolver,
        trigger="daily_report",
    )
    return {
        "event": REPORT_EVENT,
        "schema": PAYLOAD_SCHEMA,
        "payload_id": payload["id"],
        "delivered": bool(
            legacy_receipt.get("delivered") or managed.get("delivered")
        ),
        "legacy": legacy_receipt,
        "managed": managed,
        "checked_at": now_iso(),
    }


def generate_daily_report(
    database,
    data_root: Path | str,
    state=None,
    *,
    day: str | None = None,
    trigger: str = "api",
    generated_by: str | None = None,
    push: bool = False,
    settings: Settings | None = None,
    transport=None,
    sleeper=time.sleep,
    logger: logging.Logger | None = None,
    resolver=None,
) -> dict[str, Any]:
    selected_day = validate_day(day)
    with database.connect() as db:
        summary = build_daily_summary(
            db,
            data_root,
            state,
            day=selected_day,
            trigger=trigger,
            generated_by=generated_by,
        )
    with database.write() as db:
        revision = upsert_daily_report(
            db, summary, trigger=trigger, generated_by=generated_by
        )
    response = dict(summary)
    response.update(
        {"revision": revision, "stored": True, "cached": False, "webhook": None}
    )
    if push:
        receipt = push_daily_report(
            settings,
            database,
            response,
            transport=transport,
            sleeper=sleeper,
            logger=logger,
            resolver=resolver,
        )
        update_report_webhook_receipt(database, selected_day, receipt)
        response["webhook"] = receipt
    return response


def ensure_report_schema(database) -> None:
    from ..delivery import migrations as delivery_migrations
    from . import migrations as library_migrations

    library_migrations.ensure_schema(database)
    delivery_migrations.ensure_schema(database)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.library.reports",
        description="Generate (and optionally push) the daily Tela operations report.",
    )
    parser.add_argument("--data-root", default=None, help="override Settings.data_root")
    parser.add_argument("--day", default=None, help="UTC day YYYY-MM-DD (default today)")
    parser.add_argument(
        "--push",
        action="store_true",
        help="push via legacy env webhook and managed report.daily subscriptions",
    )
    args = parser.parse_args(argv)
    settings = (
        Settings(data_root=Path(args.data_root).expanduser().resolve())
        if args.data_root
        else load_settings()
    )
    database = Database(settings.db_path)
    database.init()
    ensure_report_schema(database)
    report = generate_daily_report(
        database,
        settings.data_root,
        None,
        day=args.day,
        trigger="cli",
        generated_by="cli",
        push=bool(args.push),
        settings=settings,
        logger=LOGGER,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    raise SystemExit(main())


__all__ = [
    "PAYLOAD_SCHEMA",
    "REPORT_EVENT",
    "REPORT_SCHEMA",
    "build_daily_report_payload",
    "build_daily_summary",
    "ensure_report_schema",
    "generate_daily_report",
    "get_daily_report",
    "get_stored_report",
    "main",
    "push_daily_report",
    "today_utc",
    "validate_day",
]
