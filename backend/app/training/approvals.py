"""Approval queue wrapper sharing the core ``approval_request`` table.

The audio API owns the generic ``/api/v1/approvals`` endpoints.  Training
reuses the exact same table and event names (``approval.requested`` /
``approval.decided``) so an owner can approve training, promote and external
export requests from the same queue without a second approval store.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import uuid4

from ..core import events
from ..core.errors import Error
from .common import dumps, now_iso

JOB_APPROVAL_TYPES = frozenset(
    {"training", "training_job", "skill_promote", "promote", "external_export", "training_export"}
)
PROMOTE_APPROVAL_TYPES = frozenset(
    {"skill_promote", "training_promote", "promote", "training", "training_job"}
)
EXPORT_APPROVAL_TYPES = frozenset(
    {"external_export", "training_export", "skill_export", "dataset_export", "export", "training"}
)


def fetch_approval(db, approval_id: str) -> dict[str, Any]:
    row = db.execute(
        "SELECT * FROM approval_request WHERE id=?", (approval_id,)
    ).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="approval", id=approval_id)
    return dict(row)


def create_approval(
    db,
    *,
    kind: str,
    target: str,
    requested_by: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    approval_id = "apr_" + uuid4().hex
    now = now_iso()
    db.execute(
        "INSERT INTO approval_request(id,type,target,requested_by,status,decided_by,reason,"
        "created_at,payload_json,decided_at,updated_at) "
        "VALUES(?,?,?,?,'pending',NULL,NULL,?,?,NULL,?)",
        (
            approval_id,
            kind,
            target,
            requested_by,
            now,
            dumps(payload or {}),
            now,
        ),
    )
    events.append(
        db,
        "approval.requested",
        approval_id,
        {
            "approval_id": approval_id,
            "type": kind,
            "target": target,
            "requested_by": requested_by,
        },
    )
    return fetch_approval(db, approval_id)


def _normalize_targets(targets: Iterable[str | None]) -> set[str]:
    result: set[str] = set()
    for target in targets:
        if target is None:
            continue
        text = str(target).strip()
        if text:
            result.add(text)
    return result


def _target_matches(approval_target: str | None, targets: set[str]) -> bool:
    if not targets:
        return True
    target = str(approval_target or "").strip()
    if not target:
        return False
    if target in targets or target in ("*", "all"):
        return True
    for candidate in targets:
        if target in (f"skill:{candidate}", f"dataset:{candidate}", f"job:{candidate}", f"training:{candidate}"):
            return True
    return False


def ensure_status_approved(row: dict[str, Any]) -> dict[str, Any]:
    status = str(row.get("status") or "").lower()
    if status == "approved":
        return row
    if status == "rejected":
        raise Error(
            "approval_rejected",
            403,
            approval_id=row.get("id"),
            type=row.get("type"),
            target=row.get("target"),
        )
    if status == "expired":
        raise Error("approval_expired", 409, approval_id=row.get("id"))
    raise Error(
        "approval_pending",
        409,
        approval_id=row.get("id"),
        approval_status=status or "pending",
        type=row.get("type"),
        target=row.get("target"),
    )


def require_approval(
    db,
    *,
    approval_request_id: str | None,
    allowed_types: Iterable[str],
    targets: Iterable[str | None],
    allow_bypass: bool = False,
) -> dict[str, Any] | None:
    """Resolve an approved ``approval_request`` or raise 403/404/409.

    With ``allow_bypass=True`` and no explicit approval id, returns ``None``
    when no matching approval exists (admin path for promote).  Pending or
    rejected requests always raise so a declined request cannot be ignored.
    """

    allowed = {item.lower() for item in allowed_types}
    target_set = _normalize_targets(targets)
    if approval_request_id:
        row = fetch_approval(db, approval_request_id)
        kind = str(row.get("type") or "").lower()
        if allowed and kind not in allowed:
            raise Error(
                "approval_type_mismatch",
                409,
                approval_id=row.get("id"),
                type=row.get("type"),
                allowed=sorted(allowed),
            )
        if not _target_matches(row.get("target"), target_set):
            raise Error(
                "approval_target_mismatch",
                409,
                approval_id=row.get("id"),
                target=row.get("target"),
            )
        return ensure_status_approved(row)

    rows = db.execute(
        "SELECT * FROM approval_request ORDER BY created_at DESC, id DESC"
    ).fetchall()
    pending: dict[str, Any] | None = None
    rejected: dict[str, Any] | None = None
    for raw in rows:
        row = dict(raw)
        kind = str(row.get("type") or "").lower()
        if allowed and kind not in allowed:
            continue
        if not _target_matches(row.get("target"), target_set):
            continue
        status = str(row.get("status") or "").lower()
        if status == "approved":
            return row
        if status == "pending" and pending is None:
            pending = row
        if status == "rejected" and rejected is None:
            rejected = row
    if pending is not None:
        raise Error(
            "approval_pending",
            409,
            approval_id=pending.get("id"),
            type=pending.get("type"),
            target=pending.get("target"),
        )
    if rejected is not None:
        raise Error(
            "approval_rejected",
            403,
            approval_id=rejected.get("id"),
            type=rejected.get("type"),
            target=rejected.get("target"),
        )
    if allow_bypass:
        return None
    raise Error(
        "approval_required",
        409,
        allowed_types=sorted(allowed),
        targets=sorted(target_set),
    )


def approval_summary(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row.get("id"),
        "type": row.get("type"),
        "target": row.get("target"),
        "status": row.get("status"),
        "requested_by": row.get("requested_by"),
        "decided_by": row.get("decided_by"),
        "reason": row.get("reason"),
        "created_at": row.get("created_at"),
        "decided_at": row.get("decided_at"),
    }
