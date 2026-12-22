"""Render deletion: soft delete metadata + safe disk reclamation.

Renders exist in two tables: the rich ``gen_render`` row and the core
``render`` mirror. ``DELETE /renders/{id}`` soft-deletes both (``deleted_at`` /
``deleted_by``) and, after the delete transaction commits, unlinks the render's
output/sidecar files inside ``data_root`` to release disk space. Shared
content-addressed ref blobs under ``renders/refs`` are never deleted (other
queued renders / retakes may use them; see ``docs/API_AND_MCP.md``).

Deletion is guarded: a render referenced by any cut, review, training dataset
item, delivery artifact or a non-terminal generation/job/production job returns
409 ``render_in_use``. An admin token can override non-job references with
``force=true`` (``cascade=true`` is accepted as a documented alias of
``force``; it does not mutate any referencing rows). Active jobs always block.
An explicit admin ``force=true&force_unblock=true`` with ``unblock_reason``
cancels exactly the referencing active jobs first (see ``core.job_unblock``);
the shared-path check is repeated at purge time after the soft-delete commit.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from ..core import events
from ..core.auth import Principal
from ..core.errors import Error
from ..core.job_unblock import unblock_active_jobs
from ..core.resource_refs import path_shared_with_active_resource
from .store import now_iso

logger = logging.getLogger(__name__)

TERMINAL_JOB_STATES = frozenset({"succeeded", "failed", "cancelled"})
PRODUCTION_TERMINAL_STATES = frozenset(
    {
        "succeeded",
        "partial",
        "failed",
        "awaiting_human_review",
        "completed",
        "cancelled",
    }
)


def _table_exists(db, table: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )


def _table_columns(db, table: str) -> set[str]:
    if not _table_exists(db, table):
        return set()
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _check_series_access(user: Principal, series_id: str | None) -> None:
    if series_id is None:
        if user.series is not None:
            raise Error(
                "forbidden",
                403,
                reason="series_scoped_token_cannot_access_unscoped_resource",
            )
        return
    user.check(series_id)


def _parse_render_ids(raw: Any) -> list[str]:
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if isinstance(item, str)]


def _row_deleted(row, columns: set[str]) -> bool:
    if row is None:
        return False
    data = dict(row)
    if "deleted_at" in columns and data.get("deleted_at"):
        return True
    return str(data.get("status") or "").strip().lower() == "deleted"


def _render_series_id(db, gen_row, core_row) -> str | None:
    if gen_row is not None:
        series_id = dict(gen_row).get("series_id")
        if series_id:
            return series_id
    shot_id = None
    if gen_row is not None:
        shot_id = dict(gen_row).get("shot_id")
    if not shot_id and core_row is not None:
        shot_id = dict(core_row).get("shot_id")
    if shot_id:
        row = db.execute(
            "SELECT e.series_id AS series_id, e.id AS episode_id FROM shot s "
            "JOIN episode e ON e.id=s.episode_id WHERE s.id=?",
            (shot_id,),
        ).fetchone()
        if row is not None:
            return row["series_id"]
    return None


def _render_episode_id(db, gen_row, core_row) -> str | None:
    shot_id = None
    if gen_row is not None:
        shot_id = dict(gen_row).get("shot_id")
    if not shot_id and core_row is not None:
        shot_id = dict(core_row).get("shot_id")
    if shot_id:
        row = db.execute(
            "SELECT episode_id FROM shot WHERE id=?", (shot_id,)
        ).fetchone()
        if row is not None:
            return row["episode_id"]
    return None


def _json_contains(raw: Any, needles: list[str]) -> bool:
    if not isinstance(raw, str) or not raw.strip():
        return False
    return any(needle in raw for needle in needles)


def _find_references(
    db, render_id: str, *, episode_id: str | None = None
) -> list[dict[str, Any]]:
    references: list[dict[str, Any]] = []
    if _table_exists(db, "episode_cut"):
        for row in db.execute("SELECT * FROM episode_cut ORDER BY id").fetchall():
            data = dict(row)
            matched = render_id in _parse_render_ids(data.get("render_ids_json"))
            if not matched and data.get("timeline_json"):
                try:
                    timeline = json.loads(data["timeline_json"])
                except (TypeError, ValueError):
                    timeline = None
                if isinstance(timeline, dict):
                    clips = timeline.get("clips")
                    if isinstance(clips, dict) and render_id in clips:
                        matched = True
            if matched:
                references.append(
                    {
                        "type": "cut",
                        "id": data.get("id"),
                        "episode_id": data.get("episode_id"),
                        "status": data.get("status"),
                        "version": data.get("version"),
                    }
                )
    if _table_exists(db, "review"):
        columns = _table_columns(db, "review")
        rows = db.execute(
            "SELECT * FROM review WHERE subject_type='render' AND subject_id=?",
            (render_id,),
        ).fetchall()
        for row in rows:
            data = dict(row)
            references.append(
                {
                    "type": "review",
                    "id": data.get("id"),
                    "gate": data.get("gate"),
                    "verdict": data.get("verdict"),
                    "status": data.get("status") if "status" in columns else None,
                }
            )
    if _table_exists(db, "dataset_item"):
        columns = _table_columns(db, "dataset_item")
        if {"source_type", "source_id"} <= columns:
            rows = db.execute(
                "SELECT * FROM dataset_item WHERE source_type='render' AND source_id=?",
                (render_id,),
            ).fetchall()
            for row in rows:
                data = dict(row)
                references.append(
                    {
                        "type": "dataset_item",
                        "id": data.get("id"),
                        "dataset_id": data.get("dataset_id"),
                        "status": data.get("status") if "status" in columns else None,
                    }
                )
    if _table_exists(db, "delivery_artifact"):
        columns = _table_columns(db, "delivery_artifact")
        query = "SELECT * FROM delivery_artifact"
        if "deleted_at" in columns:
            query += " WHERE deleted_at IS NULL"
        for row in db.execute(query).fetchall():
            raw = dict(row).get("metadata_json")
            if isinstance(raw, str) and render_id in raw:
                data = dict(row)
                references.append(
                    {
                        "type": "delivery_artifact",
                        "id": data.get("id"),
                        "kind": data.get("kind"),
                        "episode_id": data.get("episode_id"),
                    }
                )
    if _table_exists(db, "gen_job"):
        for row in db.execute("SELECT id,state,data_json FROM gen_job").fetchall():
            state = str(row["state"] or "")
            if state in TERMINAL_JOB_STATES:
                continue
            try:
                job = json.loads(row["data_json"])
            except (TypeError, ValueError):
                continue
            payload = job.get("payload") if isinstance(job, dict) else None
            if isinstance(payload, dict) and payload.get("render_id") == render_id:
                references.append(
                    {
                        "type": "gen_job",
                        "id": row["id"],
                        "state": state,
                        "status": state,
                        "source": "gen_job",
                        "active": True,
                    }
                )
    if _table_exists(db, "job"):
        for row in db.execute("SELECT id,status,target,type FROM job").fetchall():
            state = str(row["status"] or "")
            if state in TERMINAL_JOB_STATES:
                continue
            target = str(row["target"] or "")
            if target == render_id:
                references.append(
                    {
                        "type": "job",
                        "id": row["id"],
                        "state": state,
                        "status": state,
                        "target": target,
                        "source": "job",
                        "active": True,
                    }
                )
    # Active one-click production jobs may reference this render/episode.
    if _table_exists(db, "production_job"):
        for row in db.execute("SELECT * FROM production_job").fetchall():
            data = dict(row)
            status = str(data.get("status") or "")
            if status in PRODUCTION_TERMINAL_STATES:
                continue
            matched = render_id in str(data.get("result_json") or "") or render_id in str(
                data.get("request_json") or ""
            )
            if not matched and episode_id is not None:
                matched = data.get("episode_id") == episode_id
            if matched:
                references.append(
                    {
                        "type": "production_job",
                        "id": data.get("id"),
                        "episode_id": data.get("episode_id"),
                        "status": status,
                        "current_stage": data.get("current_stage"),
                        "active": True,
                    }
                )
    references.sort(key=lambda item: (item["type"], str(item["id"])))
    return references


def _candidate_files(gen_row, core_row) -> list[str]:
    paths: list[str] = []
    if gen_row is not None:
        data = dict(gen_row)
        for key in ("output_path", "sidecar_path", "engine_sidecar_path"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                paths.append(value)
    if core_row is not None:
        value = dict(core_row).get("path")
        if isinstance(value, str) and value.strip():
            paths.append(value)
    unique: list[str] = []
    seen: set[str] = set()
    for value in paths:
        if value not in seen:
            seen.add(value)
            unique.append(value)
    return unique


def _resolve_target(path_value: Any, root: Path) -> Path | None:
    if not isinstance(path_value, str) or not path_value.strip():
        return None
    candidate = Path(path_value)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        return candidate.resolve()
    except OSError:
        return None


def _path_shared(db, render_id: str, target: Path, root: Path) -> bool:
    """True if another live render or artifact still points at ``target``."""

    return path_shared_with_active_resource(
        db, root, target, exclude_render_id=render_id
    )


def _soft_delete_render(
    db,
    settings,
    user: Principal,
    render_id: str,
    *,
    force: bool = False,
    cascade: bool = False,
    force_unblock: bool = False,
    unblock_reason: str | None = None,
) -> dict[str, Any]:
    override = bool(force or cascade)
    if override and not user.has_scope("admin"):
        raise Error(
            "forbidden",
            403,
            reason="force_requires_admin",
            hint="deleting a referenced render requires an admin token",
        )
    if force_unblock:
        if not user.has_scope("admin"):
            raise Error(
                "forbidden",
                403,
                reason="force_unblock_requires_admin",
                hint="unblocking active jobs requires an admin token",
            )
        if not override:
            raise Error(
                "invalid_input",
                422,
                fields=["force"],
                reason="force_required_with_force_unblock",
            )
        if len(str(unblock_reason or "").strip()) < 3:
            raise Error(
                "invalid_input",
                422,
                fields=["unblock_reason"],
                reason="unblock_reason_required",
            )
    gen_columns = _table_columns(db, "gen_render")
    core_columns = _table_columns(db, "render")
    gen_row = (
        db.execute("SELECT * FROM gen_render WHERE id=?", (render_id,)).fetchone()
        if _table_exists(db, "gen_render")
        else None
    )
    core_row = (
        db.execute("SELECT * FROM render WHERE id=?", (render_id,)).fetchone()
        if _table_exists(db, "render")
        else None
    )
    if gen_row is None and core_row is None:
        raise Error("not_found", 404, resource="render", id=render_id)
    series_id = _render_series_id(db, gen_row, core_row)
    episode_id = _render_episode_id(db, gen_row, core_row)
    _check_series_access(user, series_id)
    already_deleted = _row_deleted(gen_row, gen_columns) or _row_deleted(
        core_row, core_columns
    )
    if already_deleted:
        return {
            "already_deleted": True,
            "response": {
                "id": render_id,
                "deleted": True,
                "already_deleted": True,
                "soft_deleted": True,
                "series_id": series_id,
                "file_deleted": False,
                "reclaimed_bytes": 0,
                "files_deleted": [],
                "references": [],
                "forced": False,
                "unblocked_jobs": [],
                "unblock_reason": None,
                "event": "render.deleted",
            },
            "files": [],
            "references": [],
            "forced": False,
        }

    references = _find_references(db, render_id, episode_id=episode_id)
    active_jobs = [
        item
        for item in references
        if item.get("active")
        and item["type"] in ("job", "gen_job", "production_job", "production_stage")
    ]
    stamp = now_iso()
    unblocked_jobs: list[dict[str, Any]] = []
    if active_jobs and not force_unblock:
        raise Error(
            "render_in_use",
            409,
            render_id=render_id,
            reason="active_job",
            active_jobs=active_jobs,
            references=references,
            hint="finish or cancel the generation/production job before deleting its render",
        )
    if active_jobs and force_unblock:
        unblocked_jobs = unblock_active_jobs(
            db,
            active_jobs,
            reason=unblock_reason,
            actor=user.agent,
            stamp=stamp,
        )
    if references and not override:
        raise Error(
            "render_in_use",
            409,
            render_id=render_id,
            references=references,
            hint=(
                "render is referenced by cuts/reviews/datasets/artifacts; "
                "an admin token can pass force=true or cascade=true "
                "(cascade is an alias of force)"
            ),
        )

    root = Path(settings.data_root).resolve()
    candidate_files = _candidate_files(gen_row, core_row)
    if gen_row is not None:
        assignments = ["deleted_at=?", "deleted_by=?"]
        params: list[Any] = [stamp, user.agent]
        if "status" in gen_columns:
            assignments.append("status='deleted'")
        if "updated_at" in gen_columns:
            assignments.append("updated_at=?")
            params.append(stamp)
        params.append(render_id)
        db.execute(
            f"UPDATE gen_render SET {', '.join(assignments)} WHERE id=?", params
        )
    if core_row is not None:
        assignments = []
        params = []
        if "deleted_at" in core_columns:
            assignments.extend(["deleted_at=?", "deleted_by=?"])
            params.extend([stamp, user.agent])
        if "status" in core_columns:
            assignments.append("status='deleted'")
        if "path" in core_columns:
            assignments.append("path=NULL")
        if assignments:
            params.append(render_id)
            db.execute(
                f"UPDATE render SET {', '.join(assignments)} WHERE id=?", params
            )

    file_plan: list[dict[str, Any]] = []
    processed: dict[str, dict[str, Any]] = {}
    for path_value in candidate_files:
        target = _resolve_target(path_value, root)
        if target is None:
            file_plan.append(
                {
                    "path": path_value,
                    "target": None,
                    "deleted": False,
                    "existed": False,
                    "reclaimed_bytes": 0,
                    "reason": "unresolvable_path",
                }
            )
            continue
        if str(target) in processed:
            prior = processed[str(target)]
            file_plan.append(
                {
                    "path": path_value,
                    "target": str(target),
                    "deleted": bool(prior.get("deleted")),
                    "existed": bool(prior.get("existed")),
                    "planned": bool(prior.get("planned")),
                    "reclaimed_bytes": 0,
                    "reason": prior.get("reason"),
                    "shared_with_duplicate": True,
                }
            )
            continue
        try:
            relative = target.relative_to(root).as_posix()
        except ValueError:
            result = {
                "path": path_value,
                "target": str(target),
                "deleted": False,
                "existed": False,
                "reclaimed_bytes": 0,
                "reason": "outside_data_root",
            }
            processed[str(target)] = result
            file_plan.append(result)
            continue
        if relative.startswith("renders/refs/"):
            result = {
                "path": path_value,
                "target": str(target),
                "deleted": False,
                "existed": target.is_file(),
                "reclaimed_bytes": 0,
                "reason": "shared_ref_blob",
            }
            processed[str(target)] = result
            file_plan.append(result)
            continue
        if _path_shared(db, render_id, target, root):
            result = {
                "path": path_value,
                "target": str(target),
                "deleted": False,
                "existed": target.is_file(),
                "reclaimed_bytes": 0,
                "reason": "shared_with_other_render_or_artifact",
            }
            processed[str(target)] = result
            file_plan.append(result)
            continue
        if not target.is_file():
            result = {
                "path": path_value,
                "target": str(target),
                "deleted": False,
                "existed": False,
                "reclaimed_bytes": 0,
                "reason": "file_not_found",
            }
            processed[str(target)] = result
            file_plan.append(result)
            continue
        try:
            size = int(target.stat().st_size)
        except OSError:
            size = 0
        result = {
            "path": path_value,
            "target": str(target),
            "deleted": False,
            "existed": True,
            "planned": True,
            "planned_bytes": size,
            "reclaimed_bytes": 0,
            "reason": None,
        }
        processed[str(target)] = result
        file_plan.append(result)
    # Duplicate entries referencing the same planned target must be unlinked
    # once; inherit the planned flag from the first result.
    first_planned: dict[str, dict[str, Any]] = {}
    for item in file_plan:
        target_text = item.get("target")
        if not target_text:
            continue
        if item.get("planned"):
            first_planned[target_text] = item
        elif item.get("shared_with_duplicate") and target_text in first_planned:
            item["planned"] = True
            item["deleted"] = False
    response = {
        "id": render_id,
        "deleted": True,
        "already_deleted": False,
        "soft_deleted": True,
        "series_id": series_id,
        "deleted_at": stamp,
        "deleted_by": user.agent,
        "source": "gen_render" if gen_row is not None else "render",
        "files_deleted": file_plan,
        "file_deleted": False,
        "reclaimed_bytes": 0,
        "references": references,
        "forced": override,
        "unblocked_jobs": unblocked_jobs,
        "unblock_reason": str(unblock_reason).strip() if force_unblock else None,
        "event": "render.deleted",
    }
    if cascade and not force:
        response["override_alias"] = "cascade_is_alias_of_force"
    if override and references:
        response["warnings"] = [
            "referenced by "
            + ", ".join(f"{item['type']}:{item['id']}" for item in references)
            + "; references were left intact and may now point at a deleted render"
        ]
    if unblocked_jobs:
        response["unblock_warning"] = (
            "force_unblock cancelled active jobs referencing this render: "
            + ", ".join(f"{item['type']}:{item['id']}" for item in unblocked_jobs)
        )
    return {
        "already_deleted": False,
        "response": response,
        "files": file_plan,
        "references": references,
        "forced": override,
        "unblocked_jobs": unblocked_jobs,
        "unblock_reason": str(unblock_reason).strip() if force_unblock else None,
        "series_id": series_id,
        "render_id": render_id,
    }


def _execute_purge(plan: dict[str, Any], database, root: Path) -> None:
    processed: set[str] = set()
    total = 0
    render_id = plan.get("render_id")
    for item in plan["files"]:
        target_value = item.get("target")
        if not item.get("planned") or not target_value:
            continue
        if target_value in processed:
            item["deleted"] = True
            item["reclaimed_bytes"] = 0
            continue
        processed.add(target_value)
        target = Path(target_value)
        if not target.is_relative_to(root):
            item["deleted"] = False
            item["reason"] = "outside_data_root"
            item["reclaimed_bytes"] = 0
            item.pop("planned", None)
            item.pop("planned_bytes", None)
            continue
        elif _target_shared_at_purge(database, root, target, render_id=render_id):
            item["deleted"] = False
            item["reason"] = "shared_at_purge"
            item["reclaimed_bytes"] = 0
            item.pop("planned", None)
            item.pop("planned_bytes", None)
            continue
        elif not target.is_file():
            item["deleted"] = False
            item["reason"] = "file_not_found"
            item["reclaimed_bytes"] = 0
            continue
        try:
            size = target.stat().st_size
            target.unlink()
            item["deleted"] = True
            item["reclaimed_bytes"] = int(size)
            total += int(size)
            item["reason"] = None
        except OSError as exc:
            logger.warning(
                "render file unlink failed for %s: %s", target, type(exc).__name__
            )
            item["deleted"] = False
            item["reason"] = f"unlink_failed: {type(exc).__name__}"
            item["reclaimed_bytes"] = 0
        item.pop("planned", None)
        item.pop("planned_bytes", None)
    response = plan["response"]
    response["files_deleted"] = plan["files"]
    response["file_deleted"] = any(item.get("deleted") for item in plan["files"])
    response["reclaimed_bytes"] = total


def _target_shared_at_purge(
    database,
    root: Path,
    target: Path,
    *,
    render_id: str | None = None,
) -> bool:
    """Re-check shared paths on a fresh connection right before unlinking."""

    try:
        if hasattr(database, "connect"):
            with database.connect() as db:
                return path_shared_with_active_resource(
                    db, root, target, exclude_render_id=render_id
                )
        return path_shared_with_active_resource(
            database, root, target, exclude_render_id=render_id
        )
    except Exception as exc:  # pragma: no cover - fail closed on DB errors
        logger.warning(
            "shared-path recheck failed for %s: %s", target, type(exc).__name__
        )
        return True


def _append_event(db, plan: dict[str, Any], user: Principal) -> None:
    response = plan["response"]
    events.append(
        db,
        "render.deleted",
        plan["render_id"],
        {
            "render_id": plan["render_id"],
            "series_id": plan.get("series_id"),
            "source": response["source"],
            "files_deleted": response["files_deleted"],
            "file_deleted": response["file_deleted"],
            "reclaimed_bytes": response["reclaimed_bytes"],
            "references": plan["references"],
            "forced": bool(plan.get("forced")),
            "unblocked_jobs": plan.get("unblocked_jobs") or [],
            "unblock_reason": plan.get("unblock_reason"),
            "deleted_by": user.agent,
            "agent": user.agent,
        },
        plan.get("series_id"),
    )


def delete_render_request(
    database,
    settings,
    user: Principal,
    render_id: str,
    *,
    force: bool = False,
    cascade: bool = False,
    force_unblock: bool = False,
    unblock_reason: str | None = None,
) -> dict[str, Any]:
    with database.write() as db:
        plan = _soft_delete_render(
            db,
            settings,
            user,
            render_id,
            force=force,
            cascade=cascade,
            force_unblock=force_unblock,
            unblock_reason=unblock_reason,
        )
    if plan["already_deleted"]:
        return plan["response"]
    root = Path(settings.data_root).resolve()
    _execute_purge(plan, database, root)
    with database.write() as db:
        _append_event(db, plan, user)
    return plan["response"]


def delete_render(
    db,
    settings,
    user: Principal,
    render_id: str,
    *,
    force: bool = False,
    cascade: bool = False,
    force_unblock: bool = False,
    unblock_reason: str | None = None,
) -> dict[str, Any]:
    """Backwards-compatible single-connection helper (unlinks inside tx)."""

    plan = _soft_delete_render(
        db,
        settings,
        user,
        render_id,
        force=force,
        cascade=cascade,
        force_unblock=force_unblock,
        unblock_reason=unblock_reason,
    )
    if plan["already_deleted"]:
        return plan["response"]
    root = Path(settings.data_root).resolve()
    _execute_purge(plan, db, root)
    _append_event(db, plan, user)
    return plan["response"]
