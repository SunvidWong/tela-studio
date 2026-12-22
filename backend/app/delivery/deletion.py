"""Safe deletion of delivery artifacts (soft delete + disk reclamation).

``delivery_artifact`` rows are soft-deleted (``deleted_at``/``deleted_by``) so
audit history stays intact, while the underlying file inside ``data_root`` is
unlinked to actually release disk space.  Because delivery receipts are
immutable and reference the artifact ids/paths they delivered, deletion is
guarded:

* artifacts referenced by another active artifact (export ↔ relink ↔ checksums)
  require ``cascade=true`` (the dependent artifacts are soft-deleted/deleted
  together);
* artifacts referenced by a delivery receipt, webhook outbox row or review
  evidence are refused with 409 ``artifact_in_use`` unless an ``admin`` token
  passes ``force=true`` (the receipt itself is never rewritten);
* files shared by another active artifact or outside ``data_root`` are never
  unlinked.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..core import events
from ..core.auth import Principal
from ..core.errors import Error
from .repo import artifact_row_to_dict
from .storage import now_iso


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


def find_artifact_references(
    db, artifact: dict[str, Any]
) -> list[dict[str, Any]]:
    """Return every active row that references ``artifact`` (id or path)."""

    artifact_id = str(artifact["id"])
    path = artifact.get("path")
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


def _remove_artifact_file(
    path_value: Any, root: Path, *, shared_paths: set[str]
) -> dict[str, Any]:
    if not path_value:
        return {
            "path": None,
            "existed": False,
            "deleted": False,
            "reclaimed_bytes": 0,
            "reason": "no_path",
        }
    raw = str(path_value)
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        target = candidate.resolve()
    except OSError:
        return {
            "path": raw,
            "existed": False,
            "deleted": False,
            "reclaimed_bytes": 0,
            "reason": "unresolvable_path",
        }
    if not target.is_relative_to(root):
        return {
            "path": raw,
            "existed": False,
            "deleted": False,
            "reclaimed_bytes": 0,
            "reason": "outside_data_root",
        }
    if str(target) in shared_paths:
        return {
            "path": raw,
            "existed": target.is_file(),
            "deleted": False,
            "reclaimed_bytes": 0,
            "reason": "shared_with_active_artifact",
        }
    if not target.is_file():
        return {
            "path": raw,
            "existed": False,
            "deleted": False,
            "reclaimed_bytes": 0,
            "reason": "file_not_found",
        }
    try:
        size = target.stat().st_size
        target.unlink()
    except OSError as exc:
        return {
            "path": raw,
            "existed": True,
            "deleted": False,
            "reclaimed_bytes": 0,
            "reason": f"unlink_failed: {type(exc).__name__}",
        }
    return {
        "path": raw,
        "existed": True,
        "deleted": True,
        "reclaimed_bytes": size,
        "reason": None,
    }


def delete_artifact(
    db,
    settings,
    user: Principal,
    artifact_id: str,
    *,
    cascade: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    if force and not user.has_scope("admin"):
        raise Error(
            "forbidden",
            403,
            reason="force_requires_admin",
            hint="artifact force delete requires an admin token",
        )
    row = _artifact_rows(db, artifact_id)
    episode_id = row["episode_id"]
    episode = db.execute(
        "SELECT series_id FROM episode WHERE id=?", (episode_id,)
    ).fetchone()
    if episode is not None:
        user.check(episode["series_id"])
    elif row.get("series_id"):
        user.check(row["series_id"])
    if row["deleted_at"] is not None:
        return {
            "id": artifact_id,
            "deleted": True,
            "already_deleted": True,
            "soft_deleted": True,
            "deleted_at": row["deleted_at"],
            "deleted_by": row["deleted_by"],
            "file_deleted": False,
            "reclaimed_bytes": 0,
            "cascaded": [],
            "event": "delivery.artifact.deleted",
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
    stamp = now_iso()
    file_results: dict[str, dict[str, Any]] = {}
    counted_paths: set[str] = set()
    cascaded_items: list[dict[str, Any]] = []
    total_reclaimed = 0
    # Mark all rows deleted first so shared-path checks only see remaining
    # active artifacts.
    for item in closure:
        db.execute(
            "UPDATE delivery_artifact SET deleted_at=?, deleted_by=? WHERE id=?",
            (stamp, user.agent, item["id"]),
        )
    for item in closure:
        remaining_active = db.execute(
            "SELECT id FROM delivery_artifact WHERE deleted_at IS NULL AND path=?",
            (item.get("path"),),
        ).fetchall()
        shared_paths: set[str] = set()
        if item.get("path") and remaining_active:
            try:
                shared_paths.add(str(Path(str(item["path"])).resolve()))
            except OSError:
                pass
        raw_path = item.get("path")
        cache_key = None
        if raw_path:
            candidate = Path(str(raw_path))
            if not candidate.is_absolute():
                candidate = root / candidate
            try:
                cache_key = str(candidate.resolve())
            except OSError:
                cache_key = None
        reused_result = False
        if cache_key is not None and cache_key in file_results:
            result = dict(file_results[cache_key])
            reused_result = True
        else:
            result = _remove_artifact_file(raw_path, root, shared_paths=shared_paths)
            if cache_key is not None:
                file_results[cache_key] = result
        if not reused_result and (cache_key is None or cache_key not in counted_paths):
            total_reclaimed += int(result["reclaimed_bytes"])
            if cache_key is not None:
                counted_paths.add(cache_key)
        events.append(
            db,
            "delivery.artifact.deleted",
            item["id"],
            {
                "artifact_id": item["id"],
                "episode_id": item["episode_id"],
                "series_id": item.get("series_id"),
                "kind": item["kind"],
                "version": item.get("version"),
                "cut_id": item.get("cut_id"),
                "cut_version": item.get("cut_version"),
                "path": raw_path,
                "sha256": item.get("sha256"),
                "size_bytes": item.get("size_bytes"),
                "file_deleted": bool(result["deleted"]),
                "file_deleted_reason": result["reason"],
                "reclaimed_bytes": int(result["reclaimed_bytes"]),
                "cascaded": item["id"] != artifact_id,
                "forced": bool(force),
                "deleted_by": user.agent,
                "agent": user.agent,
            },
            _artifact_series_id(db, item),
        )
        if item["id"] != artifact_id:
            cascaded_items.append(
                {
                    "id": item["id"],
                    "kind": item["kind"],
                    "path": raw_path,
                    "file_deleted": bool(result["deleted"]),
                    "file_deleted_reason": result["reason"],
                    "reclaimed_bytes": int(result["reclaimed_bytes"]),
                }
            )
    root_item = next(item for item in closure if item["id"] == artifact_id)
    root_key = None
    if root_item.get("path"):
        candidate = Path(str(root_item["path"]))
        if not candidate.is_absolute():
            candidate = root / candidate
        try:
            root_key = str(candidate.resolve())
        except OSError:
            root_key = None
    root_result = file_results.get(root_key) if root_key else None
    if root_result is None:
        root_result = _remove_artifact_file(root_item.get("path"), root, shared_paths=set())
    response = {
        "id": artifact_id,
        "episode_id": root_item["episode_id"],
        "kind": root_item["kind"],
        "deleted": True,
        "already_deleted": False,
        "soft_deleted": True,
        "deleted_at": stamp,
        "deleted_by": user.agent,
        "file_deleted": bool(root_result["deleted"]),
        "file_deleted_reason": root_result["reason"],
        "reclaimed_bytes": total_reclaimed,
        "cascaded": cascaded_items,
        "forced": bool(force),
        "references_at_force": references if force else [],
        "event": "delivery.artifact.deleted",
    }
    if force and references:
        response["warning"] = (
            "forced deletion left delivery receipts/webhooks/reviews referencing "
            "this artifact; receipts are immutable and were not rewritten"
        )
    return response
