"""Safe deletion of delivery artifacts (soft delete + disk reclamation).

``delivery_artifact`` rows are soft-deleted (``deleted_at``/``deleted_by``) so
audit history stays intact, while the underlying file inside ``data_root`` is
unlinked after the soft-delete transaction commits (so a rolled-back delete
never loses the file).  Because delivery receipts are immutable and reference
the artifact ids/paths they delivered, deletion is guarded:

* in-flight production / delivery / export jobs referencing the artifact or its
  episode always block deletion (409 ``artifact_in_use``, even for admin
  ``force``); an explicit admin-only ``force=true&force_unblock=true`` with an
  ``unblock_reason`` cancels exactly those referencing jobs and records the
  reason in the response/event (see ``core.job_unblock``);
* artifacts referenced by another active artifact (export ↔ relink ↔ checksums)
  require ``cascade=true`` (the dependent artifacts are soft-deleted/deleted
  together);
* artifacts referenced by a delivery receipt, webhook outbox row or review
  evidence are refused with 409 ``artifact_in_use`` unless an ``admin`` token
  passes ``force=true`` (the receipt itself is never rewritten);
* files shared by another active artifact or outside ``data_root`` are never
  unlinked; the shared-path check is repeated at purge time after the
  soft-delete transaction commits.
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
from .repo import artifact_row_to_dict
from .storage import now_iso

logger = logging.getLogger(__name__)

JOB_TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled"})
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
ACTIVE_JOB_REFERENCE_TYPES = frozenset(
    {"production_job", "production_stage", "job", "gen_job"}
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


def _iter_strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_strings(item)


def _json_contains(raw: Any, needles: list[str]) -> bool:
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        parsed = json.loads(raw)
        strings = list(_iter_strings(parsed))
    except (TypeError, ValueError):
        strings = [raw]
    if not strings:
        strings = [raw]
    return any(needle in text for text in strings for needle in needles)


def _artifact_needles(artifact: dict[str, Any]) -> list[str]:
    needles = [str(artifact["id"])]
    path = artifact.get("path")
    if path:
        needles.append(str(path))
    return needles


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


def find_artifact_references(
    db, artifact: dict[str, Any]
) -> list[dict[str, Any]]:
    """Return every row that references ``artifact`` (id/path/episode)."""

    artifact_id = str(artifact["id"])
    path = artifact.get("path")
    episode_id = artifact.get("episode_id")
    needles = _artifact_needles(artifact)
    references: list[dict[str, Any]] = []

    if _table_exists(db, "delivery_artifact"):
        deleted_col = "deleted_at" in _table_columns(db, "delivery_artifact")
        query = "SELECT * FROM delivery_artifact WHERE id<>?"
        if deleted_col:
            query += " AND deleted_at IS NULL"
        for row in db.execute(query, (artifact_id,)).fetchall():
            if _json_contains(row["metadata_json"], needles):
                references.append(
                    {
                        "type": "artifact",
                        "id": row["id"],
                        "kind": row["kind"],
                        "episode_id": row["episode_id"],
                    }
                )

    if _table_exists(db, "delivery_receipt"):
        for row in db.execute("SELECT * FROM delivery_receipt").fetchall():
            matched = False
            if path and (
                str(row["manifest_path"] or "") == str(path)
                or str(row["audit_report_path"] or "") == str(path)
            ):
                matched = True
            if not matched and _json_contains(row["response_json"], needles):
                matched = True
            if matched:
                references.append(
                    {
                        "type": "delivery_receipt",
                        "id": row["id"],
                        "episode_id": row["episode_id"],
                        "cut_id": row["cut_id"],
                        "cut_version": row["cut_version"],
                        "version": row["version"],
                    }
                )

    if _table_exists(db, "webhook_outbox"):
        for row in db.execute("SELECT * FROM webhook_outbox").fetchall():
            if _json_contains(row["payload_json"], needles):
                references.append(
                    {
                        "type": "webhook_outbox",
                        "id": row["id"],
                        "event": row["event"],
                        "status": row["status"],
                        "episode_id": row["episode_id"],
                    }
                )

    if _table_exists(db, "review"):
        columns = _table_columns(db, "review")
        if "evidence_json" in columns:
            for row in db.execute(
                "SELECT id, subject_type, subject_id, gate, verdict, evidence_json "
                "FROM review WHERE evidence_json IS NOT NULL"
            ).fetchall():
                if _json_contains(row["evidence_json"], needles):
                    references.append(
                        {
                            "type": "review",
                            "id": row["id"],
                            "subject_type": row["subject_type"],
                            "subject_id": row["subject_id"],
                            "gate": row["gate"],
                            "verdict": row["verdict"],
                        }
                    )

    if _table_exists(db, "production_job"):
        production_episode_cache: dict[str, str | None] = {}
        active_production_ids: set[str] = set()
        for row in db.execute("SELECT * FROM production_job").fetchall():
            data = dict(row)
            production_episode_cache[str(data["id"])] = data.get("episode_id")
            status = str(data.get("status") or "")
            if status in PRODUCTION_TERMINAL_STATES:
                continue
            matched = data.get("episode_id") == episode_id
            if not matched:
                matched = _json_contains(
                    data.get("request_json"), needles
                ) or _json_contains(data.get("result_json"), needles)
            if matched:
                active_production_ids.add(str(data["id"]))
                references.append(
                    {
                        "type": "production_job",
                        "id": data["id"],
                        "episode_id": data.get("episode_id"),
                        "status": status,
                        "current_stage": data.get("current_stage"),
                        "active": True,
                    }
                )
        if _table_exists(db, "production_stage"):
            for row in db.execute("SELECT * FROM production_stage").fetchall():
                data = dict(row)
                stage_status = str(data.get("status") or "")
                production_id = str(data.get("production_id") or "")
                active = stage_status in ("running", "in_progress") or (
                    stage_status == "pending"
                    and production_id in active_production_ids
                )
                if not active:
                    continue
                matched = production_id in active_production_ids
                if not matched:
                    production_episode = production_episode_cache.get(production_id)
                    if production_episode == episode_id:
                        matched = True
                if not matched:
                    matched = _json_contains(data.get("details_json"), needles)
                if matched:
                    references.append(
                        {
                            "type": "production_stage",
                            "id": f"{production_id}:{data.get('name')}",
                            "production_id": production_id,
                            "name": data.get("name"),
                            "status": stage_status,
                            "episode_id": production_episode_cache.get(production_id),
                            "active": True,
                        }
                    )

    if _table_exists(db, "job"):
        for row in db.execute("SELECT id,status,target,type FROM job").fetchall():
            state = str(row["status"] or "")
            if state in JOB_TERMINAL_STATES:
                continue
            target = str(row["target"] or "")
            if target in (artifact_id, str(episode_id or "")):
                references.append(
                    {
                        "type": "job",
                        "id": row["id"],
                        "status": state,
                        "target": target,
                        "type_name": row["type"],
                        "active": True,
                    }
                )

    if _table_exists(db, "gen_job"):
        for row in db.execute("SELECT id,state,data_json FROM gen_job").fetchall():
            state = str(row["state"] or "")
            if state in JOB_TERMINAL_STATES:
                continue
            data_json = row["data_json"]
            matched = _json_contains(data_json, needles)
            if not matched and episode_id:
                try:
                    job_doc = json.loads(data_json) if isinstance(data_json, str) else {}
                except (TypeError, ValueError):
                    job_doc = {}
                payload = job_doc.get("payload") if isinstance(job_doc, dict) else None
                matched = (
                    isinstance(payload, dict)
                    and payload.get("episode_id") == episode_id
                )
            if matched:
                references.append(
                    {
                        "type": "gen_job",
                        "id": row["id"],
                        "status": state,
                        "active": True,
                    }
                )

    references.sort(key=lambda item: (item["type"], str(item["id"])))
    return references


def _artifact_rows(db, artifact_id: str):
    row = db.execute(
        "SELECT * FROM delivery_artifact WHERE id=?", (artifact_id,)
    ).fetchone()
    if row is None:
        raise Error("not_found", 404, artifact_id=artifact_id)
    return row


def _collect_cascade_closure(db, root_row) -> list[dict[str, Any]]:
    root = artifact_row_to_dict(root_row)
    closure: list[dict[str, Any]] = [root]
    seen = {root["id"]}
    index = 0
    while index < len(closure):
        current = closure[index]
        index += 1
        for reference in find_artifact_references(db, current):
            if reference["type"] != "artifact":
                continue
            if reference["id"] in seen:
                continue
            row = db.execute(
                "SELECT * FROM delivery_artifact WHERE id=? AND deleted_at IS NULL",
                (reference["id"],),
            ).fetchone()
            if row is None:
                continue
            item = artifact_row_to_dict(row)
            seen.add(item["id"])
            closure.append(item)
    return closure


def _artifact_series_id(db, row) -> str | None:
    series_id = row.get("series_id")
    if series_id:
        return series_id
    episode_id = row.get("episode_id")
    if episode_id:
        episode = db.execute(
            "SELECT series_id FROM episode WHERE id=?", (episode_id,)
        ).fetchone()
        if episode is not None:
            return episode["series_id"]
    return None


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


def _active_artifact_targets(db, root: Path, exclude_ids: set[str]) -> set[str]:
    targets: set[str] = set()
    for row in db.execute(
        "SELECT id, path FROM delivery_artifact WHERE deleted_at IS NULL"
    ).fetchall():
        if row["id"] in exclude_ids:
            continue
        target = _resolve_target(row["path"], root)
        if target is not None:
            targets.add(str(target))
    return targets


def _plan_file_removal(
    db,
    item: dict[str, Any],
    root: Path,
    pending_paths: dict[str, dict[str, Any]],
    *,
    shared_targets: set[str],
) -> dict[str, Any]:
    raw = item.get("path")
    target = _resolve_target(raw, root)
    if not raw:
        return {
            "artifact_id": item["id"],
            "path": None,
            "target": None,
            "existed": False,
            "deleted": False,
            "reclaimed_bytes": 0,
            "reason": "no_path",
        }
    if target is None:
        return {
            "artifact_id": item["id"],
            "path": raw,
            "target": None,
            "existed": False,
            "deleted": False,
            "reclaimed_bytes": 0,
            "reason": "unresolvable_path",
        }
    if not target.is_relative_to(root):
        return {
            "artifact_id": item["id"],
            "path": raw,
            "target": str(target),
            "existed": False,
            "deleted": False,
            "reclaimed_bytes": 0,
            "reason": "outside_data_root",
        }
    if str(target) in shared_targets:
        return {
            "artifact_id": item["id"],
            "path": raw,
            "target": str(target),
            "existed": target.is_file(),
            "deleted": False,
            "reclaimed_bytes": 0,
            "reason": "shared_with_active_artifact",
        }
    if str(target) in pending_paths:
        base = pending_paths[str(target)]
        return {
            "artifact_id": item["id"],
            "path": raw,
            "target": str(target),
            "existed": base["existed"],
            "deleted": base["deleted"],
            "reclaimed_bytes": 0,
            "reason": base["reason"],
            "shared_with_cascade": True,
        }
    if not target.is_file():
        result = {
            "artifact_id": item["id"],
            "path": raw,
            "target": str(target),
            "existed": False,
            "deleted": False,
            "reclaimed_bytes": 0,
            "reason": "file_not_found",
        }
        pending_paths[str(target)] = result
        return result
    try:
        size = int(target.stat().st_size)
    except OSError:
        size = int(item.get("size_bytes") or 0)
    result = {
        "artifact_id": item["id"],
        "path": raw,
        "target": str(target),
        "existed": True,
        "deleted": False,  # filled after unlink outside the DB transaction
        "planned": True,
        "planned_bytes": size,
        "reclaimed_bytes": 0,
        "reason": None,
    }
    pending_paths[str(target)] = result
    return result


def _soft_delete_artifact(
    db,
    settings,
    user: Principal,
    artifact_id: str,
    *,
    cascade: bool = False,
    force: bool = False,
    force_unblock: bool = False,
    unblock_reason: str | None = None,
    expected_episode_id: str | None = None,
) -> dict[str, Any]:
    if force and not user.has_scope("admin"):
        raise Error(
            "forbidden",
            403,
            reason="force_requires_admin",
            hint="artifact force delete requires an admin token",
        )
    if force_unblock:
        if not user.has_scope("admin"):
            raise Error(
                "forbidden",
                403,
                reason="force_unblock_requires_admin",
                hint="unblocking active jobs requires an admin token",
            )
        if not force:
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
    row = _artifact_rows(db, artifact_id)
    episode_id = row["episode_id"]
    if expected_episode_id is not None and str(episode_id) != str(expected_episode_id):
        raise Error("not_found", 404, artifact_id=artifact_id)
    episode = db.execute(
        "SELECT series_id FROM episode WHERE id=?", (episode_id,)
    ).fetchone()
    series_id = (
        episode["series_id"] if episode is not None else row["series_id"]
    )
    _check_series_access(user, series_id)
    if row["deleted_at"] is not None:
        return {
            "already_deleted": True,
            "response": {
                "id": artifact_id,
                "episode_id": episode_id,
                "kind": row["kind"],
                "deleted": True,
                "already_deleted": True,
                "soft_deleted": True,
                "deleted_at": row["deleted_at"],
                "deleted_by": row["deleted_by"],
                "file_deleted": False,
                "reclaimed_bytes": 0,
                "cascaded": [],
                "unblocked_jobs": [],
                "unblock_reason": None,
                "event": "delivery.artifact.deleted",
            },
            "items": [],
            "purge_plan": [],
            "references_at_force": [],
            "forced": False,
        }

    if cascade:
        closure = _collect_cascade_closure(db, row)
    else:
        closure = [artifact_row_to_dict(row)]
    closure_ids = {item["id"] for item in closure}

    references: list[dict[str, Any]] = []
    for item in closure:
        for reference in find_artifact_references(db, item):
            if (
                reference["type"] == "artifact"
                and reference["id"] in closure_ids
                and cascade
            ):
                continue
            references.append({"artifact_id": item["id"], **reference})
    active_jobs = [
        reference
        for reference in references
        if reference.get("active")
        and reference.get("type") in ACTIVE_JOB_REFERENCE_TYPES
    ]
    stamp = now_iso()
    unblocked_jobs: list[dict[str, Any]] = []
    if active_jobs and not force_unblock:
        raise Error(
            "artifact_in_use",
            409,
            artifact_id=artifact_id,
            reason="active_job",
            active_jobs=active_jobs,
            references=references,
            hint=(
                "an in-flight production/delivery/job references this artifact "
                "(or its episode); wait for it to finish or cancel it first"
            ),
        )
    if active_jobs and force_unblock:
        unblocked_jobs = unblock_active_jobs(
            db,
            active_jobs,
            reason=unblock_reason,
            actor=user.agent,
            stamp=stamp,
        )
    if references and not (force and user.has_scope("admin")):
        hint = (
            "dependent artifacts reference this artifact; pass cascade=true to "
            "delete them together, or (admin only) force=true"
        )
        raise Error(
            "artifact_in_use",
            409,
            artifact_id=artifact_id,
            references=references,
            cascade_targets=(
                [item["id"] for item in closure if item["id"] != artifact_id]
                if cascade
                else []
            ),
            hint=hint,
        )

    root = Path(settings.data_root).resolve()
    for item in closure:
        db.execute(
            "UPDATE delivery_artifact SET deleted_at=?, deleted_by=? WHERE id=?",
            (stamp, user.agent, item["id"]),
        )
    shared_targets = _active_artifact_targets(db, root, closure_ids)
    pending_paths: dict[str, dict[str, Any]] = {}
    file_plan: list[dict[str, Any]] = []
    for item in closure:
        plan = _plan_file_removal(
            db,
            item,
            root,
            pending_paths,
            shared_targets=shared_targets,
        )
        file_plan.append(plan)
    root_plan = next(
        (plan for plan in file_plan if plan["artifact_id"] == artifact_id),
        file_plan[0],
    )
    response = {
        "id": artifact_id,
        "episode_id": episode_id,
        "kind": row["kind"],
        "deleted": True,
        "already_deleted": False,
        "soft_deleted": True,
        "deleted_at": stamp,
        "deleted_by": user.agent,
        "file_deleted": bool(root_plan["deleted"]),
        "file_deleted_reason": root_plan["reason"],
        "reclaimed_bytes": 0,
        "cascaded": [],
        "forced": bool(force),
        "references_at_force": references if force else [],
        "unblocked_jobs": unblocked_jobs,
        "unblock_reason": str(unblock_reason).strip() if force_unblock else None,
        "event": "delivery.artifact.deleted",
    }
    if force and references:
        response["warning"] = (
            "forced deletion left delivery receipts/webhooks/reviews referencing "
            "this artifact; receipts are immutable and were not rewritten"
        )
    if unblocked_jobs:
        response["unblock_warning"] = (
            "force_unblock cancelled active jobs referencing this artifact: "
            + ", ".join(f"{item['type']}:{item['id']}" for item in unblocked_jobs)
        )
    return {
        "already_deleted": False,
        "response": response,
        "items": closure,
        "purge_plan": file_plan,
        "references_at_force": references if force else [],
        "forced": bool(force),
        "unblocked_jobs": unblocked_jobs,
        "unblock_reason": str(unblock_reason).strip() if force_unblock else None,
        "root_artifact_id": artifact_id,
    }


def _execute_purge(plan: dict[str, Any], root: Path, database) -> None:
    """Unlink planned files AFTER the soft-delete transaction committed."""

    plan_items = plan["purge_plan"]
    processed_targets: set[str] = set()
    results_by_artifact: dict[str, dict[str, Any]] = {}
    total_reclaimed = 0
    for item in plan_items:
        target_value = item.get("target")
        target = Path(target_value) if target_value else None
        if target is None:
            results_by_artifact[item["artifact_id"]] = item
            continue
        target_text = str(target)
        if target_text in processed_targets:
            # Another row in the same cascade already handled this file.
            prior = results_by_artifact.get(
                next(
                    (
                        entry["artifact_id"]
                        for entry in plan_items
                        if entry.get("target") == target_text
                    ),
                    "",
                ),
                {},
            )
            if item.get("planned") or item.get("shared_with_cascade"):
                item["deleted"] = bool(prior.get("deleted"))
                item["reclaimed_bytes"] = 0
                item["reason"] = prior.get("reason")
            item.pop("planned", None)
            item.pop("planned_bytes", None)
            processed_targets.add(target_text)
            results_by_artifact[item["artifact_id"]] = item
            continue
        processed_targets.add(target_text)
        if item.get("planned"):
            if not target.is_relative_to(root):
                item["deleted"] = False
                item["reason"] = "outside_data_root"
                item["reclaimed_bytes"] = 0
            elif _target_shared_at_purge(database, root, target):
                item["deleted"] = False
                item["reason"] = "shared_at_purge"
                item["reclaimed_bytes"] = 0
            elif not target.is_file():
                item["deleted"] = False
                item["reason"] = "file_not_found"
                item["reclaimed_bytes"] = 0
            else:
                try:
                    size = target.stat().st_size
                    target.unlink()
                    item["deleted"] = True
                    item["reclaimed_bytes"] = int(size)
                    total_reclaimed += int(size)
                    item["reason"] = None
                except OSError as exc:
                    logger.warning(
                        "artifact file unlink failed for %s: %s",
                        target,
                        type(exc).__name__,
                    )
                    item["deleted"] = False
                    item["reason"] = f"unlink_failed: {type(exc).__name__}"
                    item["reclaimed_bytes"] = 0
            item.pop("planned", None)
            item.pop("planned_bytes", None)
        results_by_artifact[item["artifact_id"]] = item
    plan["total_reclaimed"] = total_reclaimed
    plan["results_by_artifact"] = results_by_artifact


def _target_shared_at_purge(database, root: Path, target: Path) -> bool:
    """Re-check shared paths on a fresh connection right before unlinking."""

    try:
        if hasattr(database, "connect"):
            with database.connect() as db:
                return path_shared_with_active_resource(db, root, target)
        return path_shared_with_active_resource(database, root, target)
    except Exception as exc:  # pragma: no cover - fail closed on DB errors
        logger.warning(
            "shared-path recheck failed for %s: %s", target, type(exc).__name__
        )
        return True


def _append_events(db, plan: dict[str, Any], user: Principal) -> None:
    if plan["already_deleted"]:
        return
    response = plan["response"]
    results = plan.get("results_by_artifact") or {}
    response["reclaimed_bytes"] = int(plan.get("total_reclaimed") or 0)
    root_plan = results.get(plan["root_artifact_id"], {})
    response["file_deleted"] = bool(root_plan.get("deleted"))
    response["file_deleted_reason"] = root_plan.get("reason")
    cascaded = []
    for item in plan["items"]:
        if item["id"] == plan["root_artifact_id"]:
            continue
        result = results.get(item["id"], {})
        cascaded.append(
            {
                "id": item["id"],
                "kind": item["kind"],
                "path": item.get("path"),
                "file_deleted": bool(result.get("deleted")),
                "file_deleted_reason": result.get("reason"),
                "reclaimed_bytes": int(result.get("reclaimed_bytes") or 0),
            }
        )
    response["cascaded"] = cascaded
    for item in plan["items"]:
        result = results.get(item["id"], {})
        events.append(
            db,
            "delivery.artifact.deleted",
            item["id"],
            {
                "artifact_id": item["id"],
                "episode_id": item["episode_id"],
                "series_id": _artifact_series_id(db, item),
                "kind": item["kind"],
                "version": item.get("version"),
                "cut_id": item.get("cut_id"),
                "cut_version": item.get("cut_version"),
                "path": item.get("path"),
                "sha256": item.get("sha256"),
                "size_bytes": item.get("size_bytes"),
                "file_deleted": bool(result.get("deleted")),
                "file_deleted_reason": result.get("reason"),
                "reclaimed_bytes": int(result.get("reclaimed_bytes") or 0),
                "cascaded": item["id"] != plan["root_artifact_id"],
                "forced": bool(plan.get("forced")),
                "unblocked_jobs": plan.get("unblocked_jobs") or [],
                "unblock_reason": plan.get("unblock_reason"),
                "deleted_by": user.agent,
                "agent": user.agent,
            },
            _artifact_series_id(db, item),
        )


def delete_artifact_request(
    database,
    settings,
    user: Principal,
    artifact_id: str,
    *,
    cascade: bool = False,
    force: bool = False,
    force_unblock: bool = False,
    unblock_reason: str | None = None,
    expected_episode_id: str | None = None,
) -> dict[str, Any]:
    """Two-phase delete: commit soft-delete first, then unlink files."""

    with database.write() as db:
        plan = _soft_delete_artifact(
            db,
            settings,
            user,
            artifact_id,
            cascade=cascade,
            force=force,
            force_unblock=force_unblock,
            unblock_reason=unblock_reason,
            expected_episode_id=expected_episode_id,
        )
    if plan["already_deleted"]:
        return plan["response"]
    root = Path(settings.data_root).resolve()
    _execute_purge(plan, root, database)
    with database.write() as db:
        _append_events(db, plan, user)
    return plan["response"]


def delete_artifact(
    db,
    settings,
    user: Principal,
    artifact_id: str,
    *,
    cascade: bool = False,
    force: bool = False,
    force_unblock: bool = False,
    unblock_reason: str | None = None,
    expected_episode_id: str | None = None,
) -> dict[str, Any]:
    """Backwards-compatible single-connection helper (unlinks inside tx).

    HTTP routes use :func:`delete_artifact_request`, which commits the soft
    delete before unlinking files.
    """

    plan = _soft_delete_artifact(
        db,
        settings,
        user,
        artifact_id,
        cascade=cascade,
        force=force,
        force_unblock=force_unblock,
        unblock_reason=unblock_reason,
        expected_episode_id=expected_episode_id,
    )
    if plan["already_deleted"]:
        return plan["response"]
    root = Path(settings.data_root).resolve()
    _execute_purge(plan, root, db)
    _append_events(db, plan, user)
    return plan["response"]
