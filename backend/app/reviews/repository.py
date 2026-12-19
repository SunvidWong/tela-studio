"""SQLite repository and policy helpers for the Review Center.

All functions take an open sqlite connection (``sqlite3.Connection`` with
``sqlite3.Row`` row factory) and are called inside the caller's transaction
for writes. ``migrations.ensure_schema`` must have been applied first; the
HTTP layer does that on every request.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from ..core import events
from ..core.errors import Error
from .models import (
    CheckItem,
    ReviewCreate,
    ReviewGate,
    ReviewMode,
    ReviewRecord,
    ReviewStatus,
    ReviewVerdict,
    SubjectType,
    VerdictRequest,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def new_review_id() -> str:
    return "rv_" + uuid4().hex


def _field(row, name: str, default=None):
    if row is None:
        return default
    try:
        value = row[name]
    except (KeyError, IndexError):
        return default
    return default if value is None else value


def _parse_tags(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return [value]
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
        if parsed is None:
            return []
        return [str(parsed)]
    return [str(value)]


def _parse_evidence(value: Any) -> dict[str, Any]:
    if value is None or value == "":
        return {}
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {"value": value}
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    return {"value": value}


def row_to_record(row) -> ReviewRecord:
    status_raw = _field(row, "status", "pending") or "pending"
    mode_raw = _field(row, "mode", "manual") or "manual"
    authoritative_raw = _field(row, "authoritative", 1)
    verdict_raw = _field(row, "verdict", None)
    return ReviewRecord(
        id=row["id"],
        subject_type=SubjectType(row["subject_type"]),
        subject_id=row["subject_id"],
        expected_version=int(row["expected_version"] or 1),
        gate=ReviewGate(row["gate"]),
        status=ReviewStatus(status_raw),
        mode=ReviewMode(mode_raw),
        authoritative=bool(authoritative_raw),
        verdict=ReviewVerdict(verdict_raw) if verdict_raw else None,
        reason_code=_field(row, "reason"),
        tags=_parse_tags(_field(row, "tags")),
        notes=_field(row, "notes"),
        confidence=_field(row, "confidence"),
        evidence=_parse_evidence(_field(row, "evidence_json")),
        reviewer=_field(row, "reviewer"),
        agent_name=_field(row, "agent_name"),
        model_name=_field(row, "model_name"),
        series_id=_field(row, "series_id"),
        contact_sheet_url=_field(row, "contact_sheet_url"),
        supersedes_id=_field(row, "supersedes_id"),
        created_at=_field(row, "created_at"),
        updated_at=_field(row, "updated_at"),
    )


@dataclass(frozen=True)
class SubjectContext:
    subject_type: SubjectType
    subject_id: str
    expected_version: int
    series_id: str | None
    author_agent: str | None
    author_model: str | None
    path: str | None = None


def _clean_author(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def resolve_subject(db, subject_type: SubjectType | str, subject_id: str) -> SubjectContext:
    """Resolve the subject's current version, series and author.

    Versions: prompt -> ``prompt_task.expected_version``; render ->
    ``render.version`` (defaults to 1); cut -> ``episode_cut.version``.
    """

    stype = SubjectType(subject_type)
    if stype is SubjectType.PROMPT:
        row = db.execute(
            """SELECT p.id,
                      p.expected_version AS current_version,
                      ep.series_id AS series_id,
                      p.author_agent AS author_agent,
                      p.model AS author_model,
                      NULL AS path
               FROM prompt_task p
               LEFT JOIN shot s ON s.id = p.shot_id
               LEFT JOIN episode ep ON ep.id = s.episode_id
               WHERE p.id = ?""",
            (subject_id,),
        ).fetchone()
    elif stype is SubjectType.RENDER:
        row = db.execute(
            """SELECT r.id,
                      COALESCE(r.version, 1) AS current_version,
                      COALESCE(ep1.series_id, ep2.series_id) AS series_id,
                      COALESCE(r.author_agent, p.author_agent) AS author_agent,
                      COALESCE(r.author_model, p.model) AS author_model,
                      r.path AS path
               FROM render r
               LEFT JOIN shot s1 ON s1.id = r.shot_id
               LEFT JOIN episode ep1 ON ep1.id = s1.episode_id
               LEFT JOIN prompt_task p ON p.id = r.prompt_id
               LEFT JOIN shot s2 ON s2.id = p.shot_id
               LEFT JOIN episode ep2 ON ep2.id = s2.episode_id
               WHERE r.id = ?""",
            (subject_id,),
        ).fetchone()
    else:  # CUT
        row = db.execute(
            """SELECT c.id,
                      COALESCE(c.version, 1) AS current_version,
                      ep.series_id AS series_id,
                      c.author_agent AS author_agent,
                      c.author_model AS author_model,
                      NULL AS path
               FROM episode_cut c
               LEFT JOIN episode ep ON ep.id = c.episode_id
               WHERE c.id = ?""",
            (subject_id,),
        ).fetchone()
    if not row:
        raise Error("not_found", 404, subject_type=str(stype), subject_id=subject_id)
    return SubjectContext(
        subject_type=stype,
        subject_id=row["id"],
        expected_version=int(row["current_version"] or 1),
        series_id=_field(row, "series_id"),
        author_agent=_clean_author(_field(row, "author_agent")),
        author_model=_clean_author(_field(row, "author_model")),
        path=_field(row, "path"),
    )


_AGENT_FAMILY_RE = re.compile(r"^[a-z]+")


def normalize_agent(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip().casefold()
    return text or None


def model_family(value: str | None) -> str | None:
    """Return the model family root (``qwen3-vl:8b`` and ``qwen4`` -> ``qwen``).

    Deliberately conservative: any two models from the same organization
    (qwen/gpt/claude/gemini/llama/...) count as the same family so an author
    model cannot be the reviewer model under a different tag or size.
    """

    if value is None:
        return None
    text = str(value).strip().casefold()
    if not text:
        return None
    text = text.split("/")[-1]
    text = text.split(":")[0]
    match = _AGENT_FAMILY_RE.match(text)
    if match:
        return match.group(0)
    return text


def check_self_review(
    ctx: SubjectContext,
    *,
    gate: ReviewGate | str,
    agent_name: str | None,
    model_name: str | None,
    principal_agent: str | None = None,
) -> None:
    """Reject self-review by author agent or model family (403).

    Two layers from plan v4.7: same ``author_agent`` (or the authenticated
    token's agent) or same model family is refused. Q2 authoritative verdicts
    additionally require a human reviewer (no ``model_name``): VLM output is
    shadow-only in the MVP.
    """

    author_agent = normalize_agent(ctx.author_agent)
    candidates = {
        normalize_agent(agent_name),
        normalize_agent(principal_agent),
    }
    candidates.discard(None)
    if author_agent and author_agent in candidates:
        raise Error(
            "self_review_forbidden",
            403,
            author_agent=ctx.author_agent,
            reviewer_agent=agent_name or principal_agent,
        )

    author_family = model_family(ctx.author_model)
    reviewer_family = model_family(model_name)
    if author_family and reviewer_family and author_family == reviewer_family:
        raise Error(
            "self_review_forbidden",
            403,
            author_model=ctx.author_model,
            reviewer_model=model_name,
            model_family=author_family,
        )

    gate_value = ReviewGate(gate)
    if gate_value is ReviewGate.Q2 and model_name:
        raise Error(
            "human_review_required",
            403,
            gate=gate_value.value,
            model_name=model_name,
        )


# ---------------------------------------------------------------------------
# Insert / fetch
# ---------------------------------------------------------------------------


def _insert(
    db,
    *,
    review_id: str | None = None,
    subject_type: SubjectType | str,
    subject_id: str,
    expected_version: int,
    gate: ReviewGate | str,
    status: ReviewStatus | str,
    mode: ReviewMode | str,
    authoritative: bool,
    verdict: ReviewVerdict | str | None = None,
    reason_code: str | None = None,
    tags: list[str] | None = None,
    notes: str | None = None,
    confidence: float | None = None,
    evidence: dict[str, Any] | None = None,
    reviewer: str | None = None,
    agent_name: str | None = None,
    model_name: str | None = None,
    series_id: str | None = None,
    contact_sheet_url: str | None = None,
    supersedes_id: str | None = None,
) -> str:
    rid = review_id or new_review_id()
    db.execute(
        """INSERT INTO review(
              id, subject_type, subject_id, expected_version, gate, verdict,
              reason, tags, evidence_json, reviewer, confidence, series_id,
              status, mode, authoritative, notes, agent_name, model_name,
              contact_sheet_url, supersedes_id, created_at, updated_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""",
        (
            rid,
            str(SubjectType(subject_type)),
            subject_id,
            int(expected_version),
            str(ReviewGate(gate)),
            None if verdict is None else str(ReviewVerdict(verdict)),
            reason_code,
            json.dumps(list(tags or [])),
            json.dumps(evidence or {}),
            reviewer,
            confidence,
            series_id,
            str(ReviewStatus(status)),
            str(ReviewMode(mode)),
            1 if authoritative else 0,
            notes,
            agent_name,
            model_name,
            contact_sheet_url,
            supersedes_id,
        ),
    )
    return rid


def fetch_review_row(db, review_id: str):
    return db.execute("SELECT * FROM review WHERE id = ?", (review_id,)).fetchone()


def get_review(db, review_id: str) -> ReviewRecord:
    row = fetch_review_row(db, review_id)
    if not row:
        raise Error("not_found", 404)
    return row_to_record(row)


def create_review(
    db,
    data: ReviewCreate,
    *,
    mode: ReviewMode = ReviewMode.MANUAL,
    status: ReviewStatus | None = None,
    authoritative: bool = True,
) -> ReviewRecord:
    """Create a review record from a validated ``ReviewCreate``."""

    ctx = resolve_subject(db, data.subject_type, data.subject_id)
    if data.expected_version != ctx.expected_version:
        raise Error(
            "stale_version",
            409,
            expected_version=ctx.expected_version,
            provided_version=data.expected_version,
        )

    if data.verdict is None:
        row_status = status or ReviewStatus.PENDING
        reviewer = data.reviewer
    else:
        row_status = status or ReviewStatus.DECIDED
        if not data.reviewer:
            raise Error("invalid_input", 422, field="reviewer")
        check_self_review(
            ctx,
            gate=data.gate,
            agent_name=data.agent_name,
            model_name=data.model_name,
        )
        reviewer = data.reviewer

    rid = _insert(
        db,
        subject_type=data.subject_type,
        subject_id=data.subject_id,
        expected_version=data.expected_version,
        gate=data.gate,
        status=row_status,
        mode=mode,
        authoritative=authoritative,
        verdict=data.verdict,
        reason_code=data.reason_code,
        tags=data.tags,
        notes=data.notes,
        confidence=data.confidence,
        evidence=data.evidence,
        reviewer=reviewer,
        agent_name=data.agent_name,
        model_name=data.model_name,
        series_id=ctx.series_id,
        contact_sheet_url=data.contact_sheet_url,
    )
    if row_status is ReviewStatus.PENDING:
        events.append(
            db,
            "review.needed",
            rid,
            {
                "review_id": rid,
                "subject_type": ctx.subject_type.value,
                "subject_id": ctx.subject_id,
                "gate": str(data.gate),
            },
            ctx.series_id,
        )
    else:
        events.append(
            db,
            "review.decided",
            rid,
            {
                "review_id": rid,
                "subject_type": ctx.subject_type.value,
                "subject_id": ctx.subject_id,
                "gate": str(data.gate),
                "verdict": None if data.verdict is None else str(data.verdict),
                "reviewer": reviewer,
            },
            ctx.series_id,
        )
    return row_to_record(fetch_review_row(db, rid))


def open_review(
    db,
    subject_type: SubjectType | str,
    subject_id: str,
    gate: ReviewGate | str,
    expected_version: int | None = None,
    *,
    contact_sheet_url: str | None = None,
    evidence: dict[str, Any] | None = None,
    notes: str | None = None,
    tags: list[str] | None = None,
    reason_code: str | None = None,
    reviewer: str | None = None,
    agent_name: str | None = None,
) -> ReviewRecord:
    """Open (or reuse) the pending review for one subject/gate/version.

    - Same subject + gate with a pending row at the current version is reused
      (idempotent; no duplicate queue entries).
    - Pending rows at an older version are marked ``superseded`` first.
    - The expected_version must match the subject's current version (409
      otherwise), so stale queue items cannot be created.
    """

    stype = SubjectType(subject_type)
    gate_value = ReviewGate(gate)
    ctx = resolve_subject(db, stype, subject_id)
    if expected_version is not None and int(expected_version) != ctx.expected_version:
        raise Error(
            "stale_version",
            409,
            expected_version=ctx.expected_version,
            provided_version=int(expected_version),
        )

    existing = db.execute(
        """SELECT * FROM review
           WHERE subject_type = ? AND subject_id = ? AND gate = ? AND status = 'pending'
           ORDER BY created_at DESC, id DESC""",
        (stype.value, subject_id, gate_value.value),
    ).fetchall()
    for row in existing:
        if int(row["expected_version"] or 0) == ctx.expected_version:
            # Reuse the pending row (no duplicate queue entry / event). When
            # the caller supplies metadata explicitly (e.g. a contact sheet
            # link or notes), update the row with those values so later
            # openers can enrich/refresh the same queue item.
            old_evidence = _parse_evidence(_field(row, "evidence_json"))
            new_evidence = dict(evidence) if evidence is not None else old_evidence
            old_tags = _parse_tags(_field(row, "tags"))
            new_tags = list(tags) if tags is not None else old_tags
            new_contact = (
                contact_sheet_url
                if contact_sheet_url is not None
                else _field(row, "contact_sheet_url")
            )
            new_notes = notes if notes is not None else _field(row, "notes")
            new_reason = reason_code if reason_code is not None else _field(row, "reason")
            new_reviewer = reviewer if reviewer is not None else _field(row, "reviewer")
            new_agent = agent_name if agent_name is not None else _field(row, "agent_name")
            changed = (
                new_evidence != old_evidence
                or new_tags != old_tags
                or new_contact != _field(row, "contact_sheet_url")
                or new_notes != _field(row, "notes")
                or new_reason != _field(row, "reason")
                or new_reviewer != _field(row, "reviewer")
                or new_agent != _field(row, "agent_name")
            )
            if changed:
                db.execute(
                    """UPDATE review
                       SET evidence_json = ?, tags = ?, contact_sheet_url = ?,
                           notes = ?, reason = ?, reviewer = ?, agent_name = ?,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (
                        json.dumps(new_evidence),
                        json.dumps(new_tags),
                        new_contact,
                        new_notes,
                        new_reason,
                        new_reviewer,
                        new_agent,
                        row["id"],
                    ),
                )
                row = fetch_review_row(db, row["id"])
            return row_to_record(row)

    supersedes_id = existing[0]["id"] if existing else None
    if existing:
        db.execute(
            """UPDATE review SET status = 'superseded', updated_at = CURRENT_TIMESTAMP
               WHERE subject_type = ? AND subject_id = ? AND gate = ? AND status = 'pending'""",
            (stype.value, subject_id, gate_value.value),
        )

    rid = _insert(
        db,
        subject_type=stype,
        subject_id=subject_id,
        expected_version=ctx.expected_version,
        gate=gate_value,
        status=ReviewStatus.PENDING,
        mode=ReviewMode.MANUAL,
        authoritative=True,
        reason_code=reason_code,
        tags=tags,
        notes=notes,
        evidence=evidence or {},
        reviewer=reviewer,
        agent_name=agent_name,
        series_id=ctx.series_id,
        contact_sheet_url=contact_sheet_url,
        supersedes_id=supersedes_id,
    )
    events.append(
        db,
        "review.needed",
        rid,
        {
            "review_id": rid,
            "subject_type": stype.value,
            "subject_id": subject_id,
            "gate": gate_value.value,
        },
        ctx.series_id,
    )
    return row_to_record(fetch_review_row(db, rid))


def record_auto_review(
    db,
    *,
    subject_type: SubjectType | str,
    subject_id: str,
    expected_version: int,
    gate: ReviewGate | str,
    checks: list[CheckItem],
    verdict: ReviewVerdict | str,
    evidence: dict[str, Any] | None = None,
    needs_human_review: bool = False,
    blocked: bool = False,
    reviewer: str = "auto",
    gate_evidence: dict[str, Any] | None = None,
) -> ReviewRecord:
    """Record a non-human technical check (Q0/Q1/Q1a) in ``review``."""

    stype = SubjectType(subject_type)
    gate_value = ReviewGate(gate)
    ctx = resolve_subject(db, stype, subject_id)
    if int(expected_version) != ctx.expected_version:
        raise Error(
            "stale_version",
            409,
            expected_version=ctx.expected_version,
            provided_version=int(expected_version),
        )
    stored_evidence = dict(evidence or {})
    if gate_evidence:
        stored_evidence.update(gate_evidence)
    stored_evidence["checks"] = [check.model_dump(mode="json") for check in checks]
    stored_evidence["needs_human_review"] = bool(needs_human_review)
    stored_evidence["blocked"] = bool(blocked)

    rid = _insert(
        db,
        subject_type=stype,
        subject_id=subject_id,
        expected_version=ctx.expected_version,
        gate=gate_value,
        status=ReviewStatus.DECIDED,
        mode=ReviewMode.AUTO,
        authoritative=True,
        verdict=ReviewVerdict(verdict),
        tags=[],
        evidence=stored_evidence,
        reviewer=reviewer,
        agent_name="system",
        model_name=None,
        series_id=ctx.series_id,
    )
    events.append(
        db,
        "review.recorded",
        rid,
        {
            "review_id": rid,
            "subject_type": stype.value,
            "subject_id": subject_id,
            "gate": gate_value.value,
            "verdict": str(ReviewVerdict(verdict)),
            "blocked": bool(blocked),
            "needs_human_review": bool(needs_human_review),
        },
        ctx.series_id,
    )
    return row_to_record(fetch_review_row(db, rid))


def record_shadow_review(
    db,
    *,
    subject_type: SubjectType | str,
    subject_id: str,
    expected_version: int,
    gate: ReviewGate | str,
    series_id: str | None,
    verdict: ReviewVerdict | str,
    reason_code: str | None = None,
    tags: list[str] | None = None,
    notes: str | None = None,
    confidence: float | None = None,
    evidence: dict[str, Any] | None = None,
    reviewer: str | None = None,
    agent_name: str | None = None,
    model_name: str | None = None,
    contact_sheet_url: str | None = None,
    review_id: str | None = None,
    event_payload: dict[str, Any] | None = None,
) -> ReviewRecord:
    """Insert a shadow-only review record (never authoritative, never pending)."""

    rid = review_id or new_review_id()
    _insert(
        db,
        review_id=rid,
        subject_type=subject_type,
        subject_id=subject_id,
        expected_version=expected_version,
        gate=gate,
        status=ReviewStatus.SHADOW,
        mode=ReviewMode.VLM_SHADOW,
        authoritative=False,
        verdict=verdict,
        reason_code=reason_code,
        tags=tags,
        notes=notes,
        confidence=confidence,
        evidence=evidence,
        reviewer=reviewer,
        agent_name=agent_name,
        model_name=model_name,
        series_id=series_id,
        contact_sheet_url=contact_sheet_url,
    )
    payload = {"review_id": rid, "shadow": True, "gate": str(ReviewGate(gate))}
    payload.update(event_payload or {})
    events.append(db, "vlm_review.done", rid, payload, series_id)
    return row_to_record(fetch_review_row(db, rid))


# ---------------------------------------------------------------------------
# Verdict submission
# ---------------------------------------------------------------------------


def apply_verdict(db, row, body: VerdictRequest, principal, request_id: str | None = None) -> dict:
    """Apply a human/authorized verdict to a pending review row.

    Policy:
    - only ``pending`` rows accept a verdict; decided/superseded/shadow rows
      are immutable (409 ``already_decided`` / ``superseded_review`` /
      ``shadow_not_verdictable``). Re-review creates a new review row via
      ``open_review`` after the subject version changes.
    - ``expected_version`` must match both the review row and the subject's
      current version, otherwise 409 ``stale_version``.
    - self-review (same author agent or model family) is refused with 403.
    - Q2 authoritative verdicts must be human (``model_name`` is refused).
    - idempotency is handled by the route via core ``idempotency.execute``.
    """

    rid = row["id"]
    status = _field(row, "status", "pending") or "pending"
    if status == ReviewStatus.DECIDED.value:
        raise Error("already_decided", 409, review_id=rid)
    if status == ReviewStatus.SUPERSEDED.value:
        raise Error("superseded_review", 409, review_id=rid)
    if status == ReviewStatus.SHADOW.value:
        raise Error("shadow_not_verdictable", 409, review_id=rid)
    if status != ReviewStatus.PENDING.value:
        raise Error("review_not_pending", 409, review_id=rid, status=status)

    row_subject_type = SubjectType(row["subject_type"])
    row_gate = ReviewGate(row["gate"])

    if body.subject_type is not None and body.subject_type is not row_subject_type:
        raise Error(
            "review_target_mismatch",
            409,
            field="subject_type",
            expected=row_subject_type.value,
            provided=body.subject_type.value,
        )
    if body.subject_id is not None and body.subject_id != row["subject_id"]:
        raise Error(
            "review_target_mismatch",
            409,
            field="subject_id",
            expected=row["subject_id"],
            provided=body.subject_id,
        )
    if body.gate is not None and body.gate is not row_gate:
        raise Error(
            "review_target_mismatch",
            409,
            field="gate",
            expected=row_gate.value,
            provided=body.gate.value,
        )

    ctx = resolve_subject(db, row_subject_type, row["subject_id"])
    row_version = int(row["expected_version"] or 0)
    if (
        body.expected_version != row_version
        or body.expected_version != ctx.expected_version
    ):
        raise Error(
            "stale_version",
            409,
            expected_version=ctx.expected_version,
            review_expected_version=row_version,
            provided_version=body.expected_version,
        )

    check_self_review(
        ctx,
        gate=row_gate,
        agent_name=body.agent_name,
        model_name=body.model_name,
        principal_agent=getattr(principal, "agent", None),
    )

    old_evidence = _parse_evidence(_field(row, "evidence_json"))
    merged_evidence = dict(old_evidence)
    merged_evidence.update(body.evidence or {})

    reason_code = body.reason_code
    if reason_code is not None:
        reason_code = reason_code.strip() or None
    reviewer_agent = body.agent_name or getattr(principal, "agent", None)

    db.execute(
        """UPDATE review
           SET status = 'decided',
               verdict = ?,
               reason = ?,
               tags = ?,
               notes = ?,
               confidence = ?,
               evidence_json = ?,
               reviewer = ?,
               agent_name = ?,
               model_name = ?,
               updated_at = CURRENT_TIMESTAMP
           WHERE id = ?""",
        (
            str(body.verdict),
            reason_code,
            json.dumps(list(body.tags)),
            body.notes,
            body.confidence,
            json.dumps(merged_evidence),
            body.reviewer,
            reviewer_agent,
            body.model_name,
            rid,
        ),
    )
    events.append(
        db,
        "review.decided",
        rid,
        {
            "review_id": rid,
            "subject_type": row_subject_type.value,
            "subject_id": row["subject_id"],
            "gate": row_gate.value,
            "verdict": str(body.verdict),
            "reason_code": reason_code,
            "tags": list(body.tags),
            "reviewer": body.reviewer,
            "agent_name": reviewer_agent,
            "model_name": body.model_name,
            "request_id": request_id,
            "expected_version": body.expected_version,
        },
        ctx.series_id,
    )
    updated = fetch_review_row(db, rid)
    return row_to_record(updated).model_dump(mode="json")


# ---------------------------------------------------------------------------
# Queue listing
# ---------------------------------------------------------------------------


def list_queue(
    db,
    *,
    subject_type: SubjectType | str | None = None,
    gate: ReviewGate | str | None = None,
    status: ReviewStatus | str | None = None,
    series: str | None = None,
) -> list[ReviewRecord]:
    """List reviews for the queue; defaults to ``status='pending'``."""

    status_value = str(ReviewStatus(status)) if status is not None else ReviewStatus.PENDING.value
    clauses = ["status = ?"]
    params: list[Any] = [status_value]
    if subject_type is not None:
        clauses.append("subject_type = ?")
        params.append(str(SubjectType(subject_type)))
    if gate is not None:
        clauses.append("gate = ?")
        params.append(str(ReviewGate(gate)))
    clauses.append("(? IS NULL OR series_id IN (SELECT value FROM json_each(?)))")
    params.extend([series, series])
    rows = db.execute(
        "SELECT * FROM review WHERE "
        + " AND ".join(clauses)
        + " ORDER BY created_at ASC, id ASC",
        params,
    ).fetchall()
    return [row_to_record(row) for row in rows]


__all__ = [
    "SubjectContext",
    "apply_verdict",
    "check_self_review",
    "create_review",
    "fetch_review_row",
    "get_review",
    "list_queue",
    "model_family",
    "new_review_id",
    "normalize_agent",
    "open_review",
    "record_auto_review",
    "record_shadow_review",
    "resolve_subject",
    "row_to_record",
]
