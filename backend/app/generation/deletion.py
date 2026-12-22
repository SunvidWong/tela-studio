"""Render deletion: soft delete metadata + safe disk reclamation.

Renders exist in two tables: the rich ``gen_render`` row and the core
``render`` mirror. ``DELETE /renders/{id}`` soft-deletes both (``deleted_at`` /
``deleted_by``) and unlinks the render's output/sidecar files inside
``data_root`` to release disk space. Shared content-addressed ref blobs under
``renders/refs`` are never deleted (other queued renders / retakes may use
them; see ``docs/API_AND_MCP.md``).

Deletion is guarded: a render referenced by any cut, review, training dataset
item, delivery artifact or a non-terminal generation job returns 409
``render_in_use``. An admin token can override non-job references with
``force=true`` or ``cascade=true`` (the referencing rows are left intact and
reported as warnings; active jobs always block).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..core import events
from ..core.auth import Principal
from ..core.errors import Error
from .store import now_iso

TERMINAL_JOB_STATES = frozenset({"succeeded", "failed", "cancelled"})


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
            "SELECT e.series_id AS series_id FROM shot s "
            "JOIN episode e ON e.id=s.episode_id WHERE s.id=?",
            (shot_id,),
        ).fetchone()
        if row is not None:
            return row["series_id"]
    return None


def _find_references(db, render_id: str) -> list[dict[str, Any]]:
    references: list[dict[str, Any]] = []
    if _table_exists(db, "episode_cut"):
        columns = _table_columns(db, "episode_cut")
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
                    {"type": "job", "id": row["id"], "state": state}
                )
    if _table_exists(db, "job"):
        for row in db.execute("SELECT id,status,target,type FROM job").fetchall():
            state = str(row["status"] or "")
            if state in TERMINAL_JOB_STATES:
                continue
            target = str(row["target"] or "")
            if target == render_id:
                references.append(
                    {"type": "job", "id": row["id"], "state": state}
                )
    references.sort(key=lambda item: (item["type"], str(item["id"])))
    return references


def _candidate_files(db, gen_row, core_row) -> list[str]:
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


def _path_shared(db, render_id: str, target: Path) -> bool:
    """True if another live render or artifact still points at ``target``."""

    target_text = str(target)
    if _table_exists(db, "gen_render"):
        columns = _table_columns(db, "gen_render")
        query = "SELECT output_path, sidecar_path, engine_sidecar_path FROM gen_render WHERE id<>?"
        if "deleted_at" in columns:
            query += " AND deleted_at IS NULL"
        for row in db.execute(query, (render_id,)).fetchall():
            for value in row:
                if isinstance(value, str) and value.strip():
                    try:
                        if str(Path(value).resolve()) == target_text:
                            return True
                    except OSError:
                        continue
    if _table_exists(db, "render"):
        columns = _table_columns(db, "render")
        query = "SELECT path FROM render WHERE id<>?"
        if "deleted_at" in columns:
            query += " AND deleted_at IS NULL"
        for row in db.execute(query, (render_id,)).fetchall():
            value = row["path"]
            if isinstance(value, str) and value.strip():
                try:
                    if str(Path(value).resolve()) == target_text:
                        return True
                except OSError:
                    continue
    if _table_exists(db, "delivery_artifact"):
        columns = _table_columns(db, "delivery_artifact")
        query = "SELECT path FROM delivery_artifact"
        if "deleted_at" in columns:
            query += " WHERE deleted_at IS NULL"
        for row in db.execute(query).fetchall():
            value = row["path"]
            if isinstance(value, str) and value.strip():
                try:
                    if str(Path(value).resolve()) == target_text:
                        return True
                except OSError:
                    continue
    return False


def _remove_file(db, render_id: str, path_value: str, root: Path) -> dict[str, Any]:
    candidate = Path(path_value)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        target = candidate.resolve()
    except OSError:
        return {
            "path": path_value,
            "deleted": False,
            "existed": False,
            "reclaimed_bytes": 0,
            "reason": "unresolvable_path",
        }
    relative = None
    try:
        relative = target.relative_to(root).as_posix()
    except ValueError:
        return {
            "path": path_value,
            "deleted": False,
            "existed": False,
            "reclaimed_bytes": 0,
            "reason": "outside_data_root",
        }
    if relative.startswith("renders/refs/"):
        return {
            "path": path_value,
            "deleted": False,
            "existed": target.is_file(),
            "reclaimed_bytes": 0,
            "reason": "shared_ref_blob",
        }
    if _path_shared(db, render_id, target):
        return {
            "path": path_value,
            "deleted": False,
            "existed": target.is_file(),
            "reclaimed_bytes": 0,
            "reason": "shared_with_other_render_or_artifact",
        }
    if not target.is_file():
        return {
            "path": path_value,
            "deleted": False,
            "existed": False,
            "reclaimed_bytes": 0,
            "reason": "file_not_found",
        }
    try:
        size = target.stat().st_size
        target.unlink()
    except OSError as exc:
        return {
            "path": path_value,
            "deleted": False,
            "existed": True,
            "reclaimed_bytes": 0,
            "reason": f"unlink_failed: {type(exc).__name__}",
        }
    return {
        "path": path_value,
        "deleted": True,
        "existed": True,
        "reclaimed_bytes": size,
        "reason": None,
    }


def delete_render(
    db,
    settings,
    user: Principal,
    render_id: str,
    *,
    force: bool = False,
    cascade: bool = False,
) -> dict[str, Any]:
    override = bool(force or cascade)
    if override and not user.has_scope("admin"):
        raise Error(
            "forbidden",
            403,
            reason="force_requires_admin",
            hint="deleting a referenced render requires an admin token",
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
    if series_id is not None:
        user.check(series_id)
    already_deleted = _row_deleted(gen_row, gen_columns) or _row_deleted(
        core_row, core_columns
    )
    if already_deleted:
        return {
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
            "event": "render.deleted",
        }

    references = _find_references(db, render_id)
    active_jobs = [item for item in references if item["type"] == "job"]
    if active_jobs:
        raise Error(
            "render_in_use",
            409,
            render_id=render_id,
            reason="active_job",
            references=references,
            hint="finish or cancel the generation job before deleting its render",
        )
    if references and not override:
        raise Error(
            "render_in_use",
            409,
            render_id=render_id,
            references=references,
            hint=(
                "render is referenced by cuts/reviews/datasets/artifacts; "
                "an admin token can pass force=true or cascade=true"
            ),
        )

    root = Path(settings.data_root).resolve()
    stamp = now_iso()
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

    files_deleted: list[dict[str, Any]] = []
    total_reclaimed = 0
    for path_value in _candidate_files(db, gen_row, core_row):
        result = _remove_file(db, render_id, path_value, root)
        files_deleted.append(result)
        total_reclaimed += int(result.get("reclaimed_bytes") or 0)
    payload = {
        "render_id": render_id,
        "series_id": series_id,
        "source": "gen_render" if gen_row is not None else "render",
        "files_deleted": files_deleted,
        "file_deleted": any(item.get("deleted") for item in files_deleted),
        "reclaimed_bytes": total_reclaimed,
        "references": references,
        "forced": override,
        "deleted_by": user.agent,
        "agent": user.agent,
    }
    events.append(db, "render.deleted", render_id, payload, series_id)
    response = {
        "id": render_id,
        "deleted": True,
        "already_deleted": False,
        "soft_deleted": True,
        "series_id": series_id,
        "deleted_at": stamp,
        "deleted_by": user.agent,
        "source": payload["source"],
        "files_deleted": files_deleted,
        "file_deleted": payload["file_deleted"],
        "reclaimed_bytes": total_reclaimed,
        "references": references,
        "forced": override,
        "event": "render.deleted",
    }
    if override and references:
        response["warnings"] = [
            "referenced by "
            + ", ".join(f"{item['type']}:{item['id']}" for item in references)
            + "; references were left intact and may now point at a deleted render"
        ]
    return response
