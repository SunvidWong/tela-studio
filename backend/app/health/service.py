"""Project health aggregation (``GET /api/v1/health/project``).

The report is read-only and deterministic: every issue is a structured item
``{code, area, message, suggestion, details}`` split into ``blocking`` and
``warnings``; passed checks are listed in ``ready``; actionable suggestions are
listed in ``next_steps``.  Stored job failures are run through the existing
``GET /jobs/{id}/diagnosis`` implementation so ``config_diagnosis`` suspicions
show up without duplicating diagnosis logic.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Any

from app.core.auth import Principal
from app.core.errors import Error
from app.generation.util import safe_text

SCHEMA = "tela.health.project/1"
MAX_LISTED = 12
DIAGNOSIS_JOB_LIMIT = 2
MAX_SERIES_ROWS = 200
MAX_EPISODE_ROWS = 1000
MAX_SHOT_ROWS = 4000
MAX_FAILED_JOB_ROWS = 100
MAX_FAILED_RENDER_ROWS = 100
MAX_LIBRARY_ROWS = 5000
PROVIDER_PROBE_BUDGET_SEC = 2.0

_ACTIVE_JOB_STATES = ("queued", "running")
_FAILED_JOB_STATES = ("failed",)

# Requirements for full-health coverage.  Nothing here is migrated by the
# health endpoint: missing items are reported as `schema_not_migrated` warnings.
_SCHEMA_REQUIREMENTS: tuple[tuple[str, str, str | None], ...] = (
    ("pipeline", "series", "characters_json"),
    ("pipeline", "episode", "current_script_version"),
    ("pipeline", "shot", "position"),
    ("pipeline", "script_version", None),
    ("library", "library_character", None),
    ("library", "library_scene", None),
    ("library", "library_asset", None),
    ("reviews", "review", "status"),
    ("reviews", "review", "series_id"),
    ("generation", "gen_render", None),
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _table_columns(db, table: str) -> set[str]:
    try:
        rows = db.execute(f"PRAGMA table_info({table})").fetchall()
    except Exception:
        return set()
    return {row[1] for row in rows}


def _table_exists(db, table: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )


def _load_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return default
    return parsed


def _as_list(value: Any) -> list[Any]:
    parsed = _load_json(value, [])
    return parsed if isinstance(parsed, list) else []


def _placeholders(values: list[str]) -> str:
    return ",".join("?" for _ in values)


def _chunked(values: list[str], size: int = 400) -> list[list[str]]:
    return [values[index : index + size] for index in range(0, len(values), size)]


def _order_by(columns: set[str], preferred: tuple[str, ...]) -> str:
    available = [name for name in preferred if name in columns]
    return f" ORDER BY {', '.join(available)}" if available else ""


# --------------------------------------------------------------------------- schema


def _missing_schema(db) -> list[str]:
    """Read-only schema check; never creates/migrates tables or columns."""

    missing: list[str] = []
    for area, table, column in _SCHEMA_REQUIREMENTS:
        columns = _table_columns(db, table)
        if not columns:
            missing.append(f"{area}.{table}")
        elif column is not None and column not in columns:
            missing.append(f"{area}.{table}.{column}")
    return missing


# --------------------------------------------------------------------------- scope


def _limited(db, sql: str, params: list[Any], limit: int, label: str, truncated: list[str]) -> list[dict[str, Any]]:
    rows = db.execute(sql + f" LIMIT {limit + 1}", params).fetchall()
    if len(rows) > limit:
        truncated.append(label)
        rows = rows[:limit]
    return [dict(row) for row in rows]


def _load_scope(
    db,
    user: Principal,
    series_id: str | None,
    episode_id: str | None,
) -> dict[str, Any]:
    allowed: list[str] | None = None
    if user.series is not None:
        parsed = _load_json(user.series, [])
        allowed = [str(item) for item in parsed] if isinstance(parsed, list) else []

    episode_rows: list[dict[str, Any]] = []
    series_rows: list[dict[str, Any]] = []
    selected_series: str | None = series_id
    truncated: list[str] = []

    episode_columns = _table_columns(db, "episode")
    shot_columns = _table_columns(db, "shot")
    episode_order = _order_by(episode_columns, ("number", "id"))
    episode_scope_order = _order_by(episode_columns, ("series_id", "number", "id"))
    shot_order = _order_by(shot_columns, ("episode_id", "position", "id"))

    if episode_id:
        row = db.execute("SELECT * FROM episode WHERE id=?", (episode_id,)).fetchone()
        if row is None:
            raise Error("not_found", 404, episode_id=episode_id)
        episode = dict(row)
        episode_series = episode.get("series_id")
        user.check(episode_series)
        if series_id and series_id != episode_series:
            raise Error(
                "invalid_input",
                422,
                fields=["series_id"],
                message="episode_id does not belong to series_id",
            )
        selected_series = episode_series
        episode_rows = [episode]

    if series_id or episode_id:
        target = series_id if series_id else selected_series
        if target is None:
            raise Error("not_found", 404, series_id=series_id)
        row = db.execute("SELECT * FROM series WHERE id=?", (target,)).fetchone()
        if row is None:
            raise Error("not_found", 404, series_id=target)
        user.check(target)
        series_rows = [dict(row)]
        if not episode_rows:
            episode_rows = _limited(
                db,
                "SELECT * FROM episode WHERE series_id=?" + episode_order,
                [target],
                MAX_EPISODE_ROWS,
                "episodes",
                truncated,
            )
    else:
        if allowed is None:
            series_rows = _limited(
                db,
                "SELECT * FROM series ORDER BY id",
                [],
                MAX_SERIES_ROWS,
                "series",
                truncated,
            )
            episode_rows = _limited(
                db,
                "SELECT * FROM episode" + episode_scope_order,
                [],
                MAX_EPISODE_ROWS,
                "episodes",
                truncated,
            )
        elif allowed:
            clauses = _placeholders(allowed)
            series_rows = _limited(
                db,
                f"SELECT * FROM series WHERE id IN ({clauses}) ORDER BY id",
                list(allowed),
                MAX_SERIES_ROWS,
                "series",
                truncated,
            )
            episode_rows = _limited(
                db,
                f"SELECT * FROM episode WHERE series_id IN ({clauses})" + episode_scope_order,
                list(allowed),
                MAX_EPISODE_ROWS,
                "episodes",
                truncated,
            )
        else:
            series_rows, episode_rows = [], []

    series_ids = [str(row["id"]) for row in series_rows]
    episode_ids = [str(row["id"]) for row in episode_rows]
    shots: list[dict[str, Any]] = []
    if episode_ids and shot_columns:
        remaining = MAX_SHOT_ROWS
        for chunk in _chunked(episode_ids):
            if remaining <= 0:
                truncated.append("shots")
                break
            rows = db.execute(
                f"SELECT * FROM shot WHERE episode_id IN ({_placeholders(chunk)})" + shot_order
                + f" LIMIT {remaining + 1}",
                chunk,
            ).fetchall()
            if len(rows) > remaining:
                truncated.append("shots")
                rows = rows[:remaining]
            shots.extend(dict(row) for row in rows)
            remaining -= len(rows)
            if len(rows) < len(chunk) and remaining <= 0:
                pass
    return {
        "series": series_rows,
        "episodes": episode_rows,
        "shots": shots,
        "series_ids": series_ids,
        "episode_ids": episode_ids,
        "shot_ids": [str(row["id"]) for row in shots],
        "series_id": series_id,
        "episode_id": episode_id,
        "allowed": allowed,
        "scoped": bool(series_id or episode_id),
        "truncated": sorted(set(truncated)),
    }


# --------------------------------------------------------------------------- data


def _load_assets(db, scope: dict[str, Any]) -> dict[str, Any]:
    characters: list[dict[str, Any]] = []
    scenes: list[dict[str, Any]] = []
    series_ids = set(scope["series_ids"])
    truncated = scope["truncated"]

    if _table_exists(db, "library_character"):
        rows = db.execute(
            "SELECT id,name,role,reference_images_json,series_id,status FROM library_character "
            f"WHERE deleted_at IS NULL AND status='active' LIMIT {MAX_LIBRARY_ROWS + 1}"
        ).fetchall()
        if len(rows) > MAX_LIBRARY_ROWS:
            truncated.append("characters")
            rows = rows[:MAX_LIBRARY_ROWS]
        for row in rows:
            item = dict(row)
            row_series = item.get("series_id")
            if scope["series_ids"] and row_series is not None and row_series not in series_ids:
                continue
            item["reference_images"] = _as_list(item.get("reference_images_json"))
            characters.append(item)
    if _table_exists(db, "library_scene"):
        rows = db.execute(
            "SELECT id,name,location,reference_images_json,series_id,status FROM library_scene "
            f"WHERE deleted_at IS NULL AND status='active' LIMIT {MAX_LIBRARY_ROWS + 1}"
        ).fetchall()
        if len(rows) > MAX_LIBRARY_ROWS:
            truncated.append("scenes")
            rows = rows[:MAX_LIBRARY_ROWS]
        for row in rows:
            item = dict(row)
            row_series = item.get("series_id")
            if scope["series_ids"] and row_series is not None and row_series not in series_ids:
                continue
            item["reference_images"] = _as_list(item.get("reference_images_json"))
            scenes.append(item)

    unverified_count = 0
    unverified_ids: list[str] = []
    if _table_exists(db, "library_asset"):
        where = ["deleted_at IS NULL", "status='active'", "license_status='unverified'"]
        params: list[Any] = []
        if scope["scoped"]:
            if scope["episode_ids"]:
                ep_ids = list(scope["episode_ids"])
                parts = [f"episode_id IN ({_placeholders(ep_ids)})"]
                params.extend(ep_ids)
                if scope["series_ids"]:
                    parts.append(f"series_id IN ({_placeholders(scope['series_ids'])})")
                    params.extend(scope["series_ids"])
                parts.append("(episode_id IS NULL AND series_id IS NULL)")
                where.append("(" + " OR ".join(parts) + ")")
            elif scope["series_ids"]:
                where.append(
                    f"(series_id IS NULL OR series_id IN ({_placeholders(scope['series_ids'])}))"
                )
                params.extend(scope["series_ids"])
            elif scope["allowed"] is not None:
                where.append("0")
        where_sql = " AND ".join(where)
        row = db.execute(
            f"SELECT COUNT(*) AS n FROM library_asset WHERE {where_sql}", params
        ).fetchone()
        unverified_count = int(row["n"] or 0) if row is not None else 0
        if unverified_count:
            unverified_ids = [
                str(item["id"])
                for item in db.execute(
                    f"SELECT id FROM library_asset WHERE {where_sql} LIMIT {MAX_LISTED}",
                    params,
                ).fetchall()
            ]
    return {
        "characters": characters,
        "scenes": scenes,
        "unverified_assets": unverified_count,
        "unverified_asset_ids": unverified_ids,
    }


def _render_summary(db, scope: dict[str, Any], shot_ids: list[str]) -> dict[str, Any]:
    shots_by_id = set(shot_ids)
    summary: dict[str, Any] = {
        "total": 0,
        "stale": 0,
        "failed": 0,
        "stale_ids": [],
        "failed_renders": [],
        "succeeded_shots": {"first_frame": set(), "video": set()},
    }
    if not _table_exists(db, "gen_render"):
        if not _table_exists(db, "render"):
            return summary
        # Legacy core ``render`` fallback (tiny schema used by core tests).
        columns = _table_columns(db, "render")
        wanted = [name for name in ("id", "shot_id", "version", "path", "status") if name in columns]
        if not wanted:
            return summary
        rows = db.execute(f"SELECT {', '.join(wanted)} FROM render LIMIT 5000").fetchall()
        failed: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            if shot_ids and str(item.get("shot_id")) not in shots_by_id:
                continue
            status = str(item.get("status") or "").lower()
            summary["total"] += 1
            if status == "succeeded":
                summary["succeeded_shots"]["video"].add(str(item.get("shot_id")))
            elif status == "failed":
                summary["failed"] += 1
                failed.append(
                    {
                        "render_id": item.get("id"),
                        "shot_id": item.get("shot_id"),
                        "type": "video",
                        "error": "failed",
                        "finished_at": None,
                    }
                )
        summary["failed_renders"] = failed[:MAX_LISTED]
        return summary

    columns = _table_columns(db, "gen_render")
    where = ["1=1"]
    params: list[Any] = []
    if "deleted_at" in columns:
        where.append("deleted_at IS NULL")
    if shot_ids:
        clauses = []
        for chunk in _chunked(shot_ids):
            clauses.append(f"shot_id IN ({_placeholders(chunk)})")
            params.extend(chunk)
        if scope["series_ids"]:
            clauses.append(f"series_id IN ({_placeholders(scope['series_ids'])})")
            params.extend(scope["series_ids"])
        where.append("(" + " OR ".join(clauses) + ")")
    elif scope["series_ids"]:
        where.append(f"series_id IN ({_placeholders(scope['series_ids'])})")
        params.extend(scope["series_ids"])
    where_sql = " AND ".join(where)

    row = db.execute(
        f"SELECT COUNT(*) AS total, "
        f"COALESCE(SUM(CASE WHEN stale=1 THEN 1 ELSE 0 END), 0) AS stale, "
        f"COALESCE(SUM(CASE WHEN lower(COALESCE(status,''))='failed' THEN 1 ELSE 0 END), 0) AS failed "
        f"FROM gen_render WHERE {where_sql}",
        params,
    ).fetchone()
    if row is not None:
        summary["total"] = int(row["total"] or 0)
        summary["stale"] = int(row["stale"] or 0)
        summary["failed"] = int(row["failed"] or 0)

    if summary["stale"]:
        summary["stale_ids"] = [
            str(item["id"])
            for item in db.execute(
                f"SELECT id FROM gen_render WHERE {where_sql} AND stale=1 LIMIT {MAX_LISTED}",
                params,
            ).fetchall()
        ]

    if shot_ids:
        base_deleted = "AND deleted_at IS NULL" if "deleted_at" in columns else ""
        for render_type in ("first_frame", "video"):
            found: set[str] = set()
            for chunk in _chunked(shot_ids):
                rows = db.execute(
                    "SELECT DISTINCT shot_id FROM gen_render WHERE 1=1 "
                    f"{base_deleted} AND shot_id IN ({_placeholders(chunk)}) "
                    "AND COALESCE(type,'video')=? "
                    "AND lower(COALESCE(status,''))='succeeded' "
                    "AND COALESCE(stale,0)=0",
                    [*chunk, render_type],
                ).fetchall()
                found.update(str(item["shot_id"]) for item in rows if item["shot_id"] is not None)
            summary["succeeded_shots"][render_type] = found

    if summary["failed"]:
        # Latest render per (shot, type); only warn when that latest one failed.
        failed_rows = db.execute(
            f"SELECT * FROM ("
            f"SELECT id,shot_id,type,version,status,error,created_at,finished_at,"
            f"ROW_NUMBER() OVER (PARTITION BY shot_id, COALESCE(type,'video') "
            f"ORDER BY version DESC, id DESC) AS rn "
            f"FROM gen_render WHERE {where_sql} AND shot_id IS NOT NULL"
            f") WHERE rn=1 AND lower(COALESCE(status,''))='failed' LIMIT {MAX_FAILED_RENDER_ROWS}",
            params,
        ).fetchall()
        failed_renders: list[dict[str, Any]] = []
        for item in failed_rows:
            shot_id = item["shot_id"]
            if shot_ids and str(shot_id) not in shots_by_id:
                continue
            failed_renders.append(
                {
                    "render_id": item["id"],
                    "shot_id": shot_id,
                    "type": str(item["type"] or "video"),
                    "error": safe_text(item["error"] or "failed"),
                    "finished_at": item["finished_at"] or item["created_at"],
                }
            )
        summary["failed_renders"] = failed_renders[:50]
    return summary


def _review_scope_where(db, scope: dict[str, Any], columns: set[str]) -> tuple[str, list[Any]]:
    if not (scope["scoped"] or scope["allowed"] is not None):
        return "", []
    clauses: list[str] = []
    params: list[Any] = []
    has_series = "series_id" in columns
    if has_series and scope["series_ids"]:
        clauses.append(f"series_id IN ({_placeholders(scope['series_ids'])})")
        params.extend(scope["series_ids"])
    subject_clauses: list[str] = []
    subject_params: list[Any] = []
    if scope["shot_ids"] and _table_exists(db, "prompt_task"):
        shot_clauses = []
        shot_params: list[Any] = []
        for chunk in _chunked(scope["shot_ids"]):
            shot_clauses.append(f"shot_id IN ({_placeholders(chunk)})")
            shot_params.extend(chunk)
        subject_clauses.append(
            "(subject_type='prompt' AND subject_id IN "
            f"(SELECT id FROM prompt_task WHERE {' OR '.join(shot_clauses)}))"
        )
        subject_params.extend(shot_params)
    if scope["shot_ids"] and _table_exists(db, "gen_render"):
        shot_clauses = []
        shot_params: list[Any] = []
        for chunk in _chunked(scope["shot_ids"]):
            shot_clauses.append(f"shot_id IN ({_placeholders(chunk)})")
            shot_params.extend(chunk)
        subject_clauses.append(
            "(subject_type='render' AND subject_id IN "
            f"(SELECT id FROM gen_render WHERE {' OR '.join(shot_clauses)}))"
        )
        subject_params.extend(shot_params)
    if scope["episode_ids"] and _table_exists(db, "episode_cut"):
        ep_clauses = []
        ep_params: list[Any] = []
        for chunk in _chunked(scope["episode_ids"]):
            ep_clauses.append(f"episode_id IN ({_placeholders(chunk)})")
            ep_params.extend(chunk)
        subject_clauses.append(
            "(subject_type='cut' AND subject_id IN "
            f"(SELECT id FROM episode_cut WHERE {' OR '.join(ep_clauses)}))"
        )
        subject_params.extend(ep_params)
    if has_series:
        if subject_clauses:
            clauses.append("(series_id IS NULL AND (" + " OR ".join(subject_clauses) + "))")
            params.extend(subject_params)
    else:
        clauses.extend(subject_clauses)
        params.extend(subject_params)
    if not clauses:
        return "1=0", []
    return "(" + " OR ".join(clauses) + ")", params


def _review_summary(db, scope: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {"total": 0, "pending": 0, "by_gate": {}, "failed": 0, "failed_ids": []}
    if not _table_exists(db, "review"):
        return summary
    columns = _table_columns(db, "review")
    if "subject_type" not in columns or "subject_id" not in columns:
        return summary
    where, params = _review_scope_where(db, scope, columns)
    status_expr = "COALESCE(status,'pending')" if "status" in columns else "'pending'"
    verdict_expr = "COALESCE(verdict,'')" if "verdict" in columns else "''"
    gate_expr = "COALESCE(gate,'?')" if "gate" in columns else "'?'"
    where_sql = f" WHERE {where}" if where else ""
    rows = db.execute(
        f"SELECT {status_expr} AS status, {verdict_expr} AS verdict, {gate_expr} AS gate, "
        f"COUNT(*) AS n FROM review{where_sql} GROUP BY 1,2,3",
        params,
    ).fetchall()
    for row in rows:
        count = int(row["n"] or 0)
        summary["total"] += count
        status = str(row["status"] or "pending")
        verdict = str(row["verdict"] or "")
        if status == "pending" and not verdict:
            summary["pending"] += count
            gate = str(row["gate"] or "?")
            summary["by_gate"][gate] = summary["by_gate"].get(gate, 0) + count
        if verdict == "fail":
            summary["failed"] += count
    if summary["failed"]:
        id_column = "id" if "id" in columns else "subject_id"
        base = f"{where} AND " if where else ""
        summary["failed_ids"] = [
            str(item[0])
            for item in db.execute(
                f"SELECT {id_column} FROM review WHERE {base}{verdict_expr or 'verdict'}='fail' "
                f"LIMIT {MAX_LISTED}",
                params,
            ).fetchall()
        ]
    return summary


def _load_episode_state(db, scope: dict[str, Any]) -> dict[str, Any]:
    episode_ids = scope["episode_ids"]
    shot_ids = scope["shot_ids"]
    shot_to_episode = {str(row["id"]): str(row.get("episode_id") or "") for row in scope["shots"]}

    prompt_task_counts: dict[str, int] = {}
    if shot_ids and _table_exists(db, "prompt_task"):
        for chunk in _chunked(shot_ids):
            rows = db.execute(
                f"SELECT COALESCE(status,'open') AS status, COUNT(*) AS n FROM prompt_task "
                f"WHERE shot_id IN ({_placeholders(chunk)}) GROUP BY COALESCE(status,'open')",
                chunk,
            ).fetchall()
            for row in rows:
                status = str(row["status"] or "open")
                prompt_task_counts[status] = prompt_task_counts.get(status, 0) + int(row["n"] or 0)

    render_summary = _render_summary(db, scope, shot_ids)

    cut_summary: dict[str, Any] = {
        "total": 0,
        "not_approved": 0,
        "unapproved_cuts": [],
        "episode_ids": set(),
    }
    if episode_ids and _table_exists(db, "episode_cut"):
        cut_columns = _table_columns(db, "episode_cut")
        pending_expr = (
            "lower(COALESCE(status,'draft'))!='frozen' OR approved_by IS NULL OR approved_by=''"
            if {"status", "approved_by"} <= cut_columns
            else "1=1"
        )
        for chunk in _chunked(episode_ids):
            row = db.execute(
                f"SELECT COUNT(*) AS total, "
                f"COALESCE(SUM(CASE WHEN {pending_expr} THEN 1 ELSE 0 END), 0) AS not_approved "
                f"FROM episode_cut WHERE episode_id IN ({_placeholders(chunk)})",
                chunk,
            ).fetchone()
            if row is not None:
                cut_summary["total"] += int(row["total"] or 0)
                cut_summary["not_approved"] += int(row["not_approved"] or 0)
            distinct_rows = db.execute(
                f"SELECT DISTINCT episode_id FROM episode_cut WHERE episode_id IN ({_placeholders(chunk)})",
                chunk,
            ).fetchall()
            cut_summary["episode_ids"].update(str(item["episode_id"]) for item in distinct_rows)
            if len(cut_summary["unapproved_cuts"]) < MAX_LISTED:
                remaining = MAX_LISTED - len(cut_summary["unapproved_cuts"])
                pending_rows = db.execute(
                    f"SELECT id FROM episode_cut WHERE episode_id IN ({_placeholders(chunk)}) "
                    f"AND ({pending_expr}) LIMIT {remaining}",
                    chunk,
                ).fetchall()
                cut_summary["unapproved_cuts"].extend(str(item["id"]) for item in pending_rows)

    script_episode_ids: set[str] = set()
    if episode_ids and _table_exists(db, "script_version"):
        for chunk in _chunked(episode_ids):
            rows = db.execute(
                f"SELECT DISTINCT episode_id FROM script_version "
                f"WHERE episode_id IN ({_placeholders(chunk)})",
                chunk,
            ).fetchall()
            script_episode_ids.update(str(item["episode_id"]) for item in rows)

    review_summary = _review_summary(db, scope)

    job_summary: dict[str, Any] = {
        "by_status": {},
        "active": 0,
        "failed": 0,
        "failed_jobs": [],
    }
    if _table_exists(db, "job"):
        job_where = "1=1"
        job_params: list[Any] = []
        if scope["series_ids"]:
            job_where += f" AND series_id IN ({_placeholders(scope['series_ids'])})"
            job_params.extend(scope["series_ids"])
        elif scope["allowed"] is not None:
            job_where += " AND 0"
        rows = db.execute(
            f"SELECT COALESCE(status,'unknown') AS status, COUNT(*) AS n FROM job "
            f"WHERE {job_where} GROUP BY COALESCE(status,'unknown')",
            job_params,
        ).fetchall()
        for row in rows:
            status = str(row["status"] or "unknown")
            job_summary["by_status"][status] = int(row["n"] or 0)
        job_summary["failed"] = sum(
            job_summary["by_status"].get(state, 0) for state in _FAILED_JOB_STATES
        )
        job_summary["active"] = sum(
            job_summary["by_status"].get(state, 0) for state in _ACTIVE_JOB_STATES
        )
        if job_summary["failed"]:
            failed_rows = db.execute(
                "SELECT id,series_id,type,target,status,error,created_at,started_at,finished_at "
                f"FROM job WHERE {job_where} AND status IN ('failed') "
                "ORDER BY COALESCE(finished_at, started_at, created_at) DESC, id DESC "
                f"LIMIT {MAX_FAILED_JOB_ROWS}",
                job_params,
            ).fetchall()
            job_summary["failed_jobs"] = [dict(row) for row in failed_rows]

    return {
        "prompt_task_counts": prompt_task_counts,
        "render_summary": render_summary,
        "cut_summary": cut_summary,
        "script_episode_ids": script_episode_ids,
        "review_summary": review_summary,
        "job_summary": job_summary,
        "shot_to_episode": shot_to_episode,
    }


# --------------------------------------------------------------------------- checks


class _CheckList:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self._seen: set[tuple[str, str]] = set()

    def add(
        self,
        code: str,
        area: str,
        message: str,
        *,
        suggestion: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        key = (code, message)
        if key in self._seen:
            return
        self._seen.add(key)
        item: dict[str, Any] = {
            "code": code,
            "area": area,
            "message": message,
        }
        if suggestion:
            item["suggestion"] = suggestion
        if details:
            item["details"] = details
        self.items.append(item)


def _services_snapshot(request, *, probe_services: bool) -> dict[str, Any]:
    runtime = request.app.state.generation
    engines: list[dict[str, Any]] = []
    try:
        engines = runtime.engines.list_engines(refresh=False)
    except Exception as exc:  # pragma: no cover - defensive
        engines = [{"id": "engines", "enabled": False, "health": {"ok": False, "status": "error", "error": safe_text(exc)}}]
    tela_serve: dict[str, Any] = {}
    try:
        tela_serve = runtime.tela_serve.status()
    except Exception as exc:  # pragma: no cover - defensive
        tela_serve = {"state": "error", "ready": False, "last_error": safe_text(exc)}

    providers: list[dict[str, Any]] = []
    registration: dict[str, Any] = {}
    routes: list[dict[str, Any]] = []
    if probe_services:
        try:
            describe_many = getattr(runtime.providers, "describe_many", None)
            if callable(describe_many):
                providers = describe_many(timeout=PROVIDER_PROBE_BUDGET_SEC, workers=4)
            else:
                providers = runtime.providers.list_providers()
        except Exception:  # pragma: no cover - defensive
            providers = []
    else:
        try:
            providers = [
                {
                    "id": provider_id,
                    "kind": type(runtime.providers.provider(provider_id)).__name__,
                    "local": bool(getattr(runtime.providers.provider(provider_id), "local", False)),
                    "enabled": True,
                    "models": list(getattr(runtime.providers.provider(provider_id), "models", []) or []),
                    "ok": True,
                    "error": None,
                }
                for provider_id in runtime.providers.ids()
            ]
        except Exception:  # pragma: no cover - defensive
            providers = []
    try:
        registration = runtime.providers.registration_status()
    except Exception:  # pragma: no cover - defensive
        registration = {}
    try:
        routes = runtime.providers.list_routes()
    except Exception:  # pragma: no cover - defensive
        routes = []

    comfyui: dict[str, Any] = {"status": "skipped", "ok": None}
    if probe_services:
        comfyui = _probe_comfyui(request)

    return {
        "engines": engines,
        "tela_serve": {
            "state": tela_serve.get("state"),
            "ready": bool(tela_serve.get("ready")),
            "base_url": tela_serve.get("base_url"),
            "last_error": safe_text(tela_serve.get("last_error")) if tela_serve.get("last_error") else None,
        },
        "providers": providers,
        "registration": {
            "ran": registration.get("ran"),
            "enabled": registration.get("enabled"),
            "reason": registration.get("reason"),
            "entries": [
                {
                    "id": entry.get("id"),
                    "kind": entry.get("kind"),
                    "source": entry.get("source"),
                    "configured": entry.get("configured"),
                    "registered": entry.get("registered"),
                    "ok": entry.get("ok"),
                    "models": entry.get("models") or [],
                    "error": safe_text(entry.get("error")) if entry.get("error") else None,
                }
                for entry in (registration.get("entries") or [])
            ],
        },
        "routes": routes,
        "comfyui": comfyui,
    }


def _probe_comfyui(request) -> dict[str, Any]:
    """Bounded ``/system_stats`` reachability probe (uses injected client)."""

    started = time.monotonic()
    try:
        from app.image_api.service import comfy_client_for

        with comfy_client_for(request) as client:
            base_url = getattr(getattr(client, "config", None), "base_url", None)
            try:
                stats = client.system_stats(timeout=2.0)
            except Exception as exc:
                error = getattr(exc, "to_dict", None)
                detail = error() if callable(error) else {"code": "comfyui_error", "message": safe_text(exc)}
                return {
                    "status": "unreachable",
                    "ok": False,
                    "base_url": base_url,
                    "latency_ms": round((time.monotonic() - started) * 1000, 1),
                    "error": detail,
                }
            system = stats.get("system") if isinstance(stats, dict) and isinstance(stats.get("system"), dict) else {}
            return {
                "status": "reachable",
                "ok": True,
                "base_url": base_url,
                "latency_ms": round((time.monotonic() - started) * 1000, 1),
                "version": system.get("comfyui_version"),
                "devices": len(stats.get("devices") or []) if isinstance(stats, dict) else 0,
                "error": None,
            }
    except Exception as exc:  # pragma: no cover - defensive
        return {
            "status": "error",
            "ok": False,
            "base_url": None,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "error": {"code": "probe_error", "message": safe_text(exc)},
        }


def _evaluate_services(
    services: dict[str, Any],
    ready: _CheckList,
    blocking: _CheckList,
    warnings: _CheckList,
) -> None:
    engines = services.get("engines") or []
    enabled_healthy = [item for item in engines if item.get("enabled") and (item.get("health") or {}).get("ok")]
    enabled_unhealthy = [item for item in engines if item.get("enabled") and not (item.get("health") or {}).get("ok")]
    disabled = [item for item in engines if not item.get("enabled")]

    if not enabled_healthy:
        blocking.add(
            "no_engine_available",
            "service",
            "沒有可用的生成引擎（tela serve 未啟動或健康檢查失敗）",
            suggestion="先啟動 tela serve（POST /engines/tela/serve/start）或檢查引擎設定，再用 GET /engines 確認健康狀態",
            details={
                "enabled": [item.get("id") for item in engines if item.get("enabled")],
                "disabled": [item.get("id") for item in disabled],
            },
        )
    else:
        ids = [str(item.get("id")) for item in enabled_healthy]
        ready.add(
            "engine_available",
            "service",
            f"可用生成引擎：{', '.join(ids)}",
            details={"engines": ids},
        )
        if set(ids) == {"mock"}:
            warnings.add(
                "mock_engine_only",
                "service",
                "目前只有 mock 引擎可用（適合本機測試，不會產生真實影片）",
                suggestion="真實生成需要啟動 tela serve 或設定其他引擎",
            )

    for item in enabled_unhealthy:
        health = item.get("health") or {}
        warnings.add(
            "engine_unhealthy",
            "service",
            f"引擎 {item.get('id')} 健康檢查失敗：{safe_text(health.get('error') or health.get('status') or 'unknown')}",
            suggestion="檢查引擎服務後重新 probe（POST /engines/{id}/probe）",
            details={"engine": item.get("id"), "status": health.get("status"), "error": safe_text(health.get("error"))},
        )
    if any(item.get("id") == "tela" for item in disabled):
        warnings.add(
            "tela_engine_disabled",
            "service",
            "tela 引擎尚未啟用（tela serve 預設關閉）",
            suggestion="需要 tela 生成時設定 TELA_TELA_ENABLED/TELA_CONFIG 並啟動 tela serve",
        )

    serve = services.get("tela_serve") or {}
    if serve.get("ready"):
        ready.add("tela_serve_ready", "service", "tela serve 已就緒", details={"base_url": serve.get("base_url")})
    elif serve.get("state") in ("starting", "stopping"):
        warnings.add(
            "tela_serve_transition",
            "service",
            f"tela serve 正在切換狀態：{serve.get('state')}",
            suggestion="等狀態變成 ready 後重試",
        )
    elif serve.get("last_error"):
        warnings.add(
            "tela_serve_last_error",
            "service",
            f"tela serve 上次錯誤：{serve.get('last_error')}",
            suggestion="查看 GET /engines/tela/serve/logs 的日誌並檢查 preset/模型路徑",
        )

    providers = services.get("providers") or []
    real_ok = [
        item
        for item in providers
        if item.get("ok") and item.get("id") != "fake"
    ]
    if real_ok:
        ids = [str(item.get("id")) for item in real_ok]
        ready.add(
            "model_provider_available",
            "service",
            f"可用模型 provider：{', '.join(ids)}",
            details={"providers": ids},
        )
    else:
        warnings.add(
            "no_model_provider",
            "service",
            "目前沒有可用的真實文字/視覺模型 provider（只有 dev 預設 fake 或全部失敗）",
            suggestion="設定 Ollama、Strata 或 OpenAI-compatible provider 環境變數，或使用接入助手產生草稿",
        )

    for item in providers:
        if item.get("id") == "fake" or item.get("ok"):
            continue
        if item.get("probe_timed_out"):
            warnings.add(
                "provider_probe_timeout",
                "service",
                f"provider {item.get('id')} 探測超過 {PROVIDER_PROBE_BUDGET_SEC:g}s 總預算，狀態未知",
                suggestion="稍後重試，或用 GET /providers/{id}/models 單獨探測；也可用 probe_services=false 略過網路探測",
                details={"provider": item.get("id")},
            )
            continue
        warnings.add(
            "provider_unhealthy",
            "service",
            f"provider {item.get('id')} 無法使用：{safe_text(item.get('error') or 'unknown')}",
            suggestion="檢查該 provider 的 base_url / API key / 網路後重新測試連線",
            details={"provider": item.get("id")},
        )

    for entry in (services.get("registration") or {}).get("entries") or []:
        if entry.get("ok") or not entry.get("configured"):
            continue
        entry_id = str(entry.get("id") or "provider")
        code = "strata_unreachable" if entry_id == "strata" else "provider_registration_failed"
        warnings.add(
            code,
            "service",
            f"{entry_id} 啟動探測失敗：{safe_text(entry.get('error') or '原因不明')}",
            suggestion="確認服務位址/憑證（Ollama、Strata、TELA_ONLINE_PROVIDERS）與網路可達性",
            details={"provider": entry_id, "source": entry.get("source")},
        )
    registered_ids = {
        str(item.get("id"))
        for item in providers
        if item.get("ok") or item.get("probe_timed_out")
    }
    if "strata" in registered_ids:
        ready.add("strata_reachable", "service", "Strata provider 已註冊且可用")
    if "ollama" in registered_ids:
        ready.add("ollama_reachable", "service", "Ollama provider 已註冊且可用")

    routes = services.get("routes") or []
    if not routes:
        warnings.add(
            "no_model_routes",
            "service",
            "尚未設定 model-routes（per-task 模型路由表為空）",
            suggestion="用 POST /model-routes/{task} 建立路由，或先設定 provider",
        )
    for route in routes:
        task = route.get("task")
        targets = route.get("targets") or []
        available = [
            target
            for target in targets
            if target.get("provider") in registered_ids
        ]
        if targets and not available:
            missing = sorted({str(target.get("provider")) for target in targets})
            blocking.add(
                "model_route_target_unavailable",
                "service",
                f"route {task} 的目標 provider 都不可用：{', '.join(missing)}",
                suggestion="先註冊/修復這些 provider，或修改該 route 的 targets",
                details={"task": task, "providers": missing},
            )
        elif targets and len(available) < len(targets):
            unavailable = [
                f"{target.get('provider')}/{target.get('model')}"
                for target in targets
                if target.get("provider") not in registered_ids
            ]
            warnings.add(
                "model_route_fallback_target_unavailable",
                "service",
                f"route {task} 有備援目標 provider 不可用：{', '.join(unavailable)}",
                suggestion="修復備援 provider 或從 route 移除失效 target",
                details={"task": task, "unavailable": unavailable},
            )

    comfyui = services.get("comfyui") or {}
    if comfyui.get("ok"):
        ready.add(
            "comfyui_reachable",
            "service",
            "ComfyUI 可達",
            details={"base_url": comfyui.get("base_url"), "version": comfyui.get("version")},
        )
    elif comfyui.get("status") == "unreachable":
        error = comfyui.get("error") or {}
        message = error.get("message") if isinstance(error, dict) else str(error)
        warnings.add(
            "comfyui_unreachable",
            "service",
            f"ComfyUI 不可達（{comfyui.get('base_url') or '未設定'}）：{safe_text(message or error)}",
            suggestion="啟動本機 ComfyUI 並確認 TELA_COMFYUI_BASE_URL；不影響 tela 影片生成",
            details={"base_url": comfyui.get("base_url")},
        )


def _evaluate_assets(
    assets: dict[str, Any],
    series_rows: list[dict[str, Any]],
    ready: _CheckList,
    warnings: _CheckList,
) -> None:
    characters = assets["characters"]
    scenes = assets["scenes"]
    unverified_count = int(assets.get("unverified_assets", 0))
    unverified_ids = assets.get("unverified_asset_ids", [])

    missing_characters = [item for item in characters if not item["reference_images"]]
    if characters and not missing_characters:
        ready.add(
            "characters_have_images",
            "asset",
            f"{len(characters)} 個角色卡都有參考圖",
        )
    if missing_characters:
        names = [str(item.get("name") or item.get("id")) for item in missing_characters]
        warnings.add(
            "character_missing_image",
            "asset",
            f"有 {len(missing_characters)} 個角色缺參考圖：{', '.join(names[:MAX_LISTED])}",
            suggestion="到資產庫補角色參考圖（至少正面全身），或重新產生角色設定圖",
            details={"characters": names[:MAX_LISTED], "count": len(missing_characters)},
        )

    missing_scenes = [item for item in scenes if not item["reference_images"]]
    if scenes and not missing_scenes:
        ready.add("scenes_have_images", "asset", f"{len(scenes)} 個場景卡都有參考圖")
    if missing_scenes:
        names = [str(item.get("name") or item.get("id")) for item in missing_scenes]
        warnings.add(
            "scene_missing_image",
            "asset",
            f"有 {len(missing_scenes)} 個場景缺參考圖：{', '.join(names[:MAX_LISTED])}",
            suggestion="到資產庫補場景參考圖（空鏡/錨點圖），避免生成時場景漂移",
            details={"scenes": names[:MAX_LISTED], "count": len(missing_scenes)},
        )

    known_names = {str(item.get("name") or "").strip().lower() for item in characters}
    missing_cards: list[str] = []
    for series in series_rows:
        for name in _as_list(series.get("characters_json")) or []:
            text = str(name).strip()
            if text and text.lower() not in known_names and text not in missing_cards:
                missing_cards.append(text)
    if missing_cards:
        warnings.add(
            "character_card_missing",
            "asset",
            f"系列引用了但資產庫沒有角色卡：{', '.join(missing_cards[:MAX_LISTED])}",
            suggestion="在資產庫建立對應角色卡，或修正系列的 characters 設定",
            details={"characters": missing_cards[:MAX_LISTED]},
        )

    if unverified_count:
        warnings.add(
            "assets_license_unverified",
            "asset",
            f"有 {unverified_count} 個資產授權狀態未驗證（unverified）",
            suggestion="在資產庫設定 license 狀態，否則嚴格交付會被授權 gate 擋下",
            details={"count": unverified_count, "assets": list(unverified_ids)[:MAX_LISTED]},
        )


def _evaluate_episodes(
    scope: dict[str, Any],
    data: dict[str, Any],
    ready: _CheckList,
    warnings: _CheckList,
) -> dict[str, Any]:
    episodes = scope["episodes"]
    shots = scope["shots"]
    episode_ids = set(scope["episode_ids"])
    shot_ids = scope["shot_ids"]
    shot_id_set = set(shot_ids)
    shot_to_episode = data["shot_to_episode"]

    prompt_task_counts = data["prompt_task_counts"]
    render_summary = data["render_summary"]
    cut_summary = data["cut_summary"]
    review_summary = data["review_summary"]
    job_summary = data["job_summary"]

    # script / shots
    shots_by_episode: dict[str, list[dict[str, Any]]] = {}
    for shot in shots:
        shots_by_episode.setdefault(str(shot.get("episode_id")), []).append(shot)
    script_episode_ids = data["script_episode_ids"]
    missing_script: list[str] = []
    for episode in episodes:
        episode_id = str(episode.get("id"))
        current = int(episode.get("current_script_version") or 0)
        has_script = current > 0 or episode_id in script_episode_ids
        if not has_script:
            # Skeleton storyboard_json on shots is not an accepted script.
            missing_script.append(episode_id)
        elif not shots_by_episode.get(episode_id):
            warnings.add(
                "episode_without_shots",
                "storyboard",
                f"集數 {episode_id} 有劇本但沒有分鏡鏡頭",
                suggestion="用 pipeline 拆分鏡或確認 shot 資料是否完整",
                details={"episode_id": episode_id},
            )
    if episodes and not missing_script:
        ready.add("episodes_scripted", "storyboard", f"{len(episodes)} 集都已有劇本")
    for episode_id in missing_script:
        warnings.add(
            "episode_script_missing",
            "storyboard",
            f"集數 {episode_id} 還沒有劇本/分鏡版本",
            suggestion="先寫或生成劇本（POST /episodes/{id}/script:generate 或 PUT /episodes/{id}/script）",
            details={"episode_id": episode_id},
        )

    # render state (SQL aggregates; no full gen_render load)
    succeeded_first = render_summary["succeeded_shots"]["first_frame"]
    succeeded_video = render_summary["succeeded_shots"]["video"]
    missing_first = [shot_id for shot_id in shot_ids if shot_id not in succeeded_first]
    missing_video = [shot_id for shot_id in shot_ids if shot_id not in succeeded_video]
    failed_renders = render_summary["failed_renders"]
    stale_count = int(render_summary["stale"])
    stale_ids = render_summary["stale_ids"]

    if shots:
        if not missing_first and not missing_video:
            ready.add(
                "shots_rendered",
                "storyboard",
                f"{len(shots)} 個分鏡的首幀與影片都已備齊",
            )
        if missing_first:
            warnings.add(
                "shots_missing_first_frame",
                "storyboard",
                f"有 {len(missing_first)} 個分鏡缺首幀（{', '.join(missing_first[:MAX_LISTED])}）",
                suggestion="先產生首幀或派發 first_frame 提示詞工單",
                details={"shots": missing_first[:MAX_LISTED], "count": len(missing_first)},
            )
        if missing_video:
            warnings.add(
                "shots_missing_video",
                "storyboard",
                f"有 {len(missing_video)} 個分鏡缺影片（{', '.join(missing_video[:MAX_LISTED])}）",
                suggestion="完成首幀後提交影片渲染（POST /shots/{id}/render）",
                details={"shots": missing_video[:MAX_LISTED], "count": len(missing_video)},
            )

    if stale_count:
        warnings.add(
            "renders_stale",
            "storyboard",
            f"有 {stale_count} 個產物已過期（stale，上游首幀或素材已更新）",
            suggestion="重新生成過期產物，或確認是否接受舊版本",
            details={"count": stale_count, "render_ids": stale_ids},
        )
    for item in failed_renders[:MAX_LISTED]:
        warnings.add(
            "render_failed",
            "storyboard",
            f"分鏡 {item['shot_id']} 的 {item['type']} 上次生成失敗：{item['error']}",
            suggestion="查看 GET /jobs/{id}/diagnosis 的配置診斷後修正再重試",
            details=item,
        )

    # prompt queue
    task_counts = prompt_task_counts
    pending_tasks = task_counts.get("open", 0) + task_counts.get("claimed", 0)
    if pending_tasks:
        warnings.add(
            "prompt_tasks_pending",
            "queue",
            f"有 {pending_tasks} 個提示詞工單尚未提交（open {task_counts.get('open', 0)}、claimed {task_counts.get('claimed', 0)}）",
            suggestion="到提示詞工坊領取/提交工單，或等待工單完成",
            details={"by_status": task_counts},
        )

    # cuts + reviews
    cut_total = int(cut_summary["total"])
    cut_not_approved = int(cut_summary["not_approved"])
    if cut_total and not cut_not_approved:
        ready.add("cuts_approved", "delivery", f"{cut_total} 個剪輯版本都已凍結批准")
    if cut_not_approved:
        warnings.add(
            "cuts_not_approved",
            "delivery",
            f"有 {cut_not_approved} 個剪輯版本尚未凍結/批准",
            suggestion="到剪輯時間線檢查並批准（POST /cuts/{id}/approve），之後才能組裝/交付",
            details={
                "count": cut_not_approved,
                "cuts": list(cut_summary["unapproved_cuts"])[:MAX_LISTED],
            },
        )
    episodes_with_video = {
        shot_to_episode.get(shot_id)
        for shot_id in succeeded_video
        if shot_id in shot_id_set
    }
    cut_episode_ids = cut_summary["episode_ids"]
    episodes_without_cut = sorted(
        episode_id
        for episode_id in episodes_with_video
        if episode_id and episode_id in episode_ids and episode_id not in cut_episode_ids
    )
    for episode_id in episodes_without_cut:
        warnings.add(
            "episode_without_cut",
            "delivery",
            f"集數 {episode_id} 已有影片但尚未建立剪輯版本",
            suggestion="到剪輯時間線建立 cut 並批准/組裝",
            details={"episode_id": episode_id},
        )

    review_total = int(review_summary["total"])
    review_pending = int(review_summary["pending"])
    review_failed = int(review_summary["failed"])
    if review_total and not review_pending:
        ready.add("reviews_clear", "review", f"沒有待審核項目（共 {review_total} 筆審核）")
    if review_pending:
        warnings.add(
            "reviews_pending",
            "review",
            f"有 {review_pending} 個待審核項目（Q0–Q3 尚未判定）",
            suggestion="到審核中心處理待審佇列（GET /reviews/queue?status=pending）",
            details={"count": review_pending, "by_gate": dict(review_summary["by_gate"])},
        )
    if review_failed:
        warnings.add(
            "reviews_failed",
            "review",
            f"有 {review_failed} 個審核判定為 fail，需修正後重審",
            suggestion="依審核證據修正產物並重新送審",
            details={"count": review_failed, "ids": list(review_summary["failed_ids"])[:MAX_LISTED]},
        )

    # jobs (SQL aggregate counts + bounded recent failures)
    counts = dict(job_summary["by_status"])
    active = int(job_summary["active"])
    if active:
        warnings.add(
            "jobs_active",
            "queue",
            f"有 {active} 個生成任務進行中/排隊中",
            suggestion="等待任務完成，或到生成任務頁查看進度/取消",
            details={"by_status": counts},
        )
    if counts.get("parked"):
        warnings.add(
            "jobs_parked",
            "queue",
            f"有 {counts['parked']} 個任務停在 parked 狀態",
            suggestion="檢查失敗原因並決定重試或取消（GET /jobs?status=parked）",
            details={"parked": counts["parked"]},
        )
    failed_jobs = job_summary["failed_jobs"]
    for job in failed_jobs[:MAX_LISTED]:
        warnings.add(
            "job_failed",
            "queue",
            f"任務 {job.get('id')} 上次失敗（{job.get('target') or job.get('type') or '-'}）：{safe_text(job.get('error') or '原因不明')}",
            suggestion="用 GET /jobs/{id}/diagnosis 查看配置診斷，修正後再重試",
            details={
                "job_id": job.get("id"),
                "target": job.get("target"),
                "error": safe_text(job.get("error")),
                "finished_at": job.get("finished_at"),
            },
        )

    last_failure: dict[str, Any] | None = None
    if failed_jobs:
        latest = failed_jobs[0]
        last_failure = {
            "kind": "job",
            "id": latest.get("id"),
            "series_id": latest.get("series_id"),
            "target": latest.get("target"),
            "type": latest.get("type"),
            "error": safe_text(latest.get("error") or "原因不明"),
            "at": latest.get("finished_at") or latest.get("created_at"),
        }
    elif failed_renders:
        latest_render = failed_renders[0]
        last_failure = {
            "kind": "render",
            "id": latest_render.get("render_id"),
            "shot_id": latest_render.get("shot_id"),
            "type": latest_render.get("type"),
            "error": latest_render.get("error"),
            "at": latest_render.get("finished_at"),
        }

    return {
        "counts": {
            "jobs": {
                "by_status": counts,
                "active": active,
                "failed": int(job_summary["failed"]),
            },
            "prompt_tasks": task_counts,
            "renders": {
                "total": int(render_summary["total"]),
                "stale": stale_count,
                "failed": int(render_summary["failed"]),
                "missing_first_frame": len(missing_first),
                "missing_video": len(missing_video),
            },
            "reviews": {
                "pending": review_pending,
                "failed": review_failed,
                "total": review_total,
            },
            "cuts": {"total": cut_total, "not_approved": cut_not_approved},
        },
        "failed_job_ids": [
            str(job.get("id")) for job in failed_jobs[:DIAGNOSIS_JOB_LIMIT]
        ],
        "last_failure": last_failure,
    }


def _collect_diagnosis(
    request,
    user: Principal,
    job_ids: list[str],
    warnings: _CheckList,
) -> list[dict[str, Any]]:
    if not job_ids:
        return []
    runtime = getattr(getattr(request, "app", None), "state", None)
    generation = getattr(runtime, "generation", None)
    if generation is None or not getattr(generation, "_initialized", False):
        # Calling job_diagnosis would call GenerationService._ready() -> runtime.init()
        # (schema writes); health must stay read-only, so skip diagnosis until the
        # generation schema has already been initialized by its own module.
        return []
    from app.qa.router import job_diagnosis

    results: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for job_id in job_ids:
        try:
            diagnosis = job_diagnosis(job_id, request, user, repeat_threshold=2)
        except Exception:
            continue
        if not isinstance(diagnosis, dict):
            continue
        suspicions = diagnosis.get("config_suspicion") or []
        next_step = diagnosis.get("next_step")
        for item in suspicions:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "config_suspicion")
            area = str(item.get("area") or "config")
            message = str(item.get("message") or code)
            key = (code, message)
            if key in seen:
                continue
            seen.add(key)
            record = {
                "job_id": job_id,
                "code": code,
                "area": area,
                "severity": item.get("severity"),
                "message": safe_text(message, 400),
                "suggested_fix": safe_text(item.get("suggested_fix"), 500),
                "next_step": next_step,
            }
            results.append(record)
            warnings.add(
                "config_diagnosis_suspicion",
                "config",
                f"配置診斷疑點（{area}/{code}）：{record['message']}",
                suggestion=record["suggested_fix"] or "依配置診斷修正 preset/採樣/首幀/音訊/提示詞後重試",
                details={k: record[k] for k in ("job_id", "code", "area", "severity", "next_step")},
            )
    return results


def _build_next_steps(blocking: _CheckList, warnings: _CheckList) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for priority, source in (("blocking", blocking), ("warning", warnings)):
        for item in source.items:
            message = item.get("suggestion") or item.get("message")
            key = f"{item['code']}:{message}"
            if key in seen:
                continue
            seen.add(key)
            step: dict[str, Any] = {
                "code": item["code"],
                "priority": priority,
                "area": item["area"],
                "message": message,
            }
            if item.get("suggestion"):
                step["reason"] = item["message"]
            steps.append(step)
    return steps[:24]


# --------------------------------------------------------------------------- entry


def build_project_health(
    request,
    user: Principal,
    *,
    series_id: str | None = None,
    episode_id: str | None = None,
    probe_services: bool = True,
) -> dict[str, Any]:
    database = request.app.state.db
    with database.connect() as db:
        missing_schema = _missing_schema(db)
        scope = _load_scope(db, user, series_id or None, episode_id or None)
        assets = _load_assets(db, scope)
        data = _load_episode_state(db, scope)
    services = _services_snapshot(request, probe_services=probe_services)

    ready = _CheckList()
    blocking = _CheckList()
    warnings = _CheckList()
    if missing_schema:
        warnings.add(
            "schema_not_migrated",
            "schema",
            f"部分模組 schema 尚未初始化：{', '.join(missing_schema[:12])}",
            suggestion=(
                "先呼叫對應模組端點一次（例如 /series、/library/characters、/reviews/queue、/providers）"
                "或由啟動流程套用遷移；health 端點本身唯讀、不會自動遷移"
            ),
            details={"missing": missing_schema, "count": len(missing_schema)},
        )
    if scope["truncated"]:
        warnings.add(
            "scope_truncated",
            "schema",
            f"專案體檢資料量超過單次上限，已截斷：{', '.join(scope['truncated'])}",
            suggestion="用 series_id 或 episode_id 縮小 scope 以取得完整結果",
            details={"truncated": list(scope["truncated"])},
        )
    _evaluate_services(services, ready, blocking, warnings)
    _evaluate_assets(assets, scope["series"], ready, warnings)
    state = _evaluate_episodes(scope, data, ready, warnings)
    diagnosis = _collect_diagnosis(request, user, state["failed_job_ids"], warnings)
    next_steps = _build_next_steps(blocking, warnings)

    if blocking.items:
        status = "blocked"
    elif warnings.items:
        status = "warning"
    else:
        status = "ready"

    if not blocking.items and not warnings.items:
        summary = (
            f"體檢通過：{len(scope['series'])} 部系列、{len(scope['episodes'])} 集、"
            f"{len(scope['shots'])} 個分鏡、{len(assets['characters'])} 個角色、"
            f"{len(assets['scenes'])} 個場景都沒問題。"
        )
    else:
        summary = f"有 {len(blocking.items)} 項卡住、{len(warnings.items)} 項待處理"
        if not blocking.items:
            summary = f"沒有卡住項，有 {len(warnings.items)} 項待處理"

    return {
        "schema": SCHEMA,
        "checked_at": _now_iso(),
        "status": status,
        "ok": not blocking.items,
        "ready": ready.items,
        "blocking": blocking.items,
        "warnings": warnings.items,
        "next_steps": next_steps,
        "summary": summary,
        "scope": {
            "series_id": scope["series_id"],
            "episode_id": scope["episode_id"],
            "series": scope["series_ids"],
            "episodes": scope["episode_ids"],
            "shot_count": len(scope["shots"]),
        },
        "counts": {
            "series": len(scope["series"]),
            "episodes": len(scope["episodes"]),
            "shots": len(scope["shots"]),
            "characters": len(assets["characters"]),
            "scenes": len(assets["scenes"]),
            **state["counts"],
        },
        "last_failure": state["last_failure"],
        "config_diagnosis": diagnosis,
        "services": services,
    }


__all__ = ["SCHEMA", "build_project_health"]
