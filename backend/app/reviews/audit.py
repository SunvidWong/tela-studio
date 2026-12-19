"""Per-episode audit report aggregation for the Review Center."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..core.errors import Error
from . import repository
from .models import ReviewGate, ReviewStatus, ReviewVerdict

_GATE_VALUES = [gate.value for gate in ReviewGate]
_STATUS_VALUES = [status.value for status in ReviewStatus]
_VERDICT_VALUES = [verdict.value for verdict in ReviewVerdict]


def _zero_status() -> dict[str, int]:
    return {status: 0 for status in _STATUS_VALUES}


def _zero_verdicts() -> dict[str, int]:
    return {verdict: 0 for verdict in _VERDICT_VALUES}


def _placeholders(values: list[str]) -> str:
    return ",".join("?" for _ in values)


def episode_audit_report(db, episode_id: str, user) -> dict[str, Any]:
    """Summarize reviews/verdicts for one episode (series scope enforced)."""

    episode = db.execute(
        "SELECT id, series_id, status FROM episode WHERE id = ?", (episode_id,)
    ).fetchone()
    if not episode:
        raise Error("not_found", 404, episode_id=episode_id)
    user.check(episode["series_id"])

    prompt_ids = [
        row["id"]
        for row in db.execute(
            """SELECT p.id FROM prompt_task p
               JOIN shot s ON s.id = p.shot_id
               WHERE s.episode_id = ?""",
            (episode_id,),
        )
    ]
    render_ids = [
        row["id"]
        for row in db.execute(
            """SELECT r.id FROM render r
               LEFT JOIN shot s ON s.id = r.shot_id
               LEFT JOIN prompt_task p ON p.id = r.prompt_id
               LEFT JOIN shot sp ON sp.id = p.shot_id
               WHERE COALESCE(s.episode_id, sp.episode_id) = ?""",
            (episode_id,),
        )
    ]
    cuts = [
        {
            "id": row["id"],
            "version": int(row["version"] or 1),
            "status": row["status"],
            "approved_by": row["approved_by"],
            "created_at": row["created_at"],
        }
        for row in db.execute(
            """SELECT id, version, status, approved_by, created_at
               FROM episode_cut WHERE episode_id = ?
               ORDER BY COALESCE(version, 1) DESC, created_at DESC""",
            (episode_id,),
        )
    ]

    filters: list[str] = []
    params: list[Any] = []
    if prompt_ids:
        filters.append(f"(subject_type = 'prompt' AND subject_id IN ({_placeholders(prompt_ids)}))")
        params.extend(prompt_ids)
    if render_ids:
        filters.append(f"(subject_type = 'render' AND subject_id IN ({_placeholders(render_ids)}))")
        params.extend(render_ids)
    cut_ids = [cut["id"] for cut in cuts]
    if cut_ids:
        filters.append(f"(subject_type = 'cut' AND subject_id IN ({_placeholders(cut_ids)}))")
        params.extend(cut_ids)

    rows = []
    if filters:
        rows = db.execute(
            "SELECT * FROM review WHERE "
            + " OR ".join(filters)
            + " ORDER BY created_at ASC, id ASC",
            params,
        ).fetchall()

    by_status = _zero_status()
    by_mode: dict[str, int] = {}
    by_verdict = _zero_verdicts()  # authoritative verdicts only
    shadow_by_verdict = _zero_verdicts()
    gates: dict[str, dict[str, Any]] = {
        gate: {
            "total": 0,
            "by_status": _zero_status(),
            "verdicts": _zero_verdicts(),
            "shadow_suggestions": _zero_verdicts(),
        }
        for gate in _GATE_VALUES
    }
    reviews: list[dict[str, Any]] = []
    pending_ids: list[str] = []

    for row in rows:
        record = repository.row_to_record(row)
        status = record.status.value
        gate = record.gate.value
        by_status[status] = by_status.get(status, 0) + 1
        by_mode[record.mode.value] = by_mode.get(record.mode.value, 0) + 1
        gate_summary = gates[gate]
        gate_summary["total"] += 1
        gate_summary["by_status"][status] = gate_summary["by_status"].get(status, 0) + 1

        if record.verdict is not None:
            verdict = record.verdict.value
            if record.authoritative:
                by_verdict[verdict] = by_verdict.get(verdict, 0) + 1
                gate_summary["verdicts"][verdict] = (
                    gate_summary["verdicts"].get(verdict, 0) + 1
                )
            else:
                shadow_by_verdict[verdict] = shadow_by_verdict.get(verdict, 0) + 1
                gate_summary["shadow_suggestions"][verdict] = (
                    gate_summary["shadow_suggestions"].get(verdict, 0) + 1
                )

        if record.status is ReviewStatus.PENDING:
            pending_ids.append(record.id)

        reviews.append(
            {
                "id": record.id,
                "subject_type": record.subject_type.value,
                "subject_id": record.subject_id,
                "expected_version": record.expected_version,
                "gate": gate,
                "status": status,
                "mode": record.mode.value,
                "authoritative": record.authoritative,
                "verdict": record.verdict.value if record.verdict else None,
                "reason_code": record.reason_code,
                "tags": record.tags,
                "reviewer": record.reviewer,
                "agent_name": record.agent_name,
                "model_name": record.model_name,
                "confidence": record.confidence,
                "contact_sheet_url": record.contact_sheet_url,
                "created_at": record.created_at,
                "updated_at": record.updated_at,
            }
        )

    latest_cut = cuts[0] if cuts else None
    q3_decided = [
        record
        for record in (repository.row_to_record(row) for row in rows)
        if record.gate is ReviewGate.Q3
        and record.subject_type.value == "cut"
        and record.status is ReviewStatus.DECIDED
        and record.authoritative
        and record.verdict in (ReviewVerdict.PASS, ReviewVerdict.PASS_FLAGGED)
    ]
    q3_approved = bool(
        latest_cut
        and any(
            record.subject_id == latest_cut["id"]
            and record.expected_version == latest_cut["version"]
            for record in q3_decided
        )
    )

    return {
        "episode_id": episode["id"],
        "series_id": episode["series_id"],
        "episode_status": episode["status"],
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total_reviews": len(reviews),
        "pending_review_ids": pending_ids,
        "by_status": by_status,
        "by_mode": by_mode,
        "by_verdict": by_verdict,
        "shadow_by_verdict": shadow_by_verdict,
        "gates": gates,
        "cuts": cuts,
        "q3": {
            "latest_cut_id": latest_cut["id"] if latest_cut else None,
            "latest_cut_version": latest_cut["version"] if latest_cut else None,
            "approved": q3_approved,
            "delivery_blocked": not q3_approved,
        },
        "reviews": reviews,
    }
