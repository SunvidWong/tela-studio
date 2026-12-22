"""Per-episode audit report aggregation for the Review Center.

The report keeps the original v1 top-level keys (``total_reviews``,
``by_status``, ``by_mode``, ``by_verdict``, ``shadow_by_verdict``, ``gates``,
``cuts``, ``q3``, ``reviews``) for backwards compatibility and adds a stable
v2 layer:

* ``q0`` / ``q1`` / ``q1a`` / ``q2`` / ``q3_summary`` - per-gate summaries
  including automatic Q1/Q1a check results and Q0/Q3 outcomes,
* ``vlm_shadow`` - shadow-only VLM suggestions with provider/model/request id,
* ``pending`` / ``rejected`` / ``overrides`` / ``superseded`` - queue and
  human-override views,
* ``delivery_summary`` - tolerant look at frozen cuts / tracks / delivery
  artifacts (no import of the delivery module; missing tables are reported as
  unavailable rather than failing),
* ``schema_version`` - stable report schema marker.

Only whitelisted metadata is copied into the report; evidence strings are
redacted so API keys / bearer tokens never leak.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from ..core.errors import Error
from . import repository
from .models import ReviewGate, ReviewMode, ReviewRecord, ReviewStatus, ReviewVerdict

SCHEMA_VERSION = "tela.episode_audit_report/2"

_GATE_VALUES = [gate.value for gate in ReviewGate]
_STATUS_VALUES = [status.value for status in ReviewStatus]
_VERDICT_VALUES = [verdict.value for verdict in ReviewVerdict]

_SECRET_KEY_RE = re.compile(r"(api[_-]?key|secret|token|password|authorization)", re.I)
_BEARER_RE = re.compile(r"Bearer\s+\S+", re.I)
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{6,}\b")


def _zero_status() -> dict[str, int]:
    return dict.fromkeys(_STATUS_VALUES, 0)


def _zero_verdicts() -> dict[str, int]:
    return dict.fromkeys(_VERDICT_VALUES, 0)


def _placeholders(values: list[str]) -> str:
    return ",".join("?" for _ in values)


def _redact_text(value: Any, limit: int = 500) -> Any:
    if not isinstance(value, str):
        return value
    text = _BEARER_RE.sub("Bearer [redacted]", value)
    text = _SK_RE.sub("[redacted]", text)
    return text[:limit]


def _safe_value(value: Any, *, depth: int = 0) -> Any:
    """Recursively strip secret-looking keys and redact token strings."""

    if depth > 6:
        return "[truncated]"
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if _SECRET_KEY_RE.search(name):
                continue
            result[name] = _safe_value(item, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [_safe_value(item, depth=depth + 1) for item in value[:50]]
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _redact_text(str(value))


def _parse_json(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _table_names(db) -> set[str]:
    try:
        return {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    except Exception:
        return set()


def _table_columns(db, table: str) -> set[str]:
    try:
        return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
    except Exception:
        return set()


def _check_summary(record: ReviewRecord) -> list[dict[str, Any]]:
    checks = record.evidence.get("checks") if isinstance(record.evidence, dict) else None
    if not isinstance(checks, list):
        return []
    summary: list[dict[str, Any]] = []
    for check in checks[:50]:
        if not isinstance(check, Mapping):
            continue
        summary.append(
            {
                "name": _redact_text(check.get("name"), 120),
                "status": str(check.get("status") or "unsure"),
                "measured": _safe_value(check.get("measured")),
                "threshold": _safe_value(check.get("threshold")),
                "message": _redact_text(check.get("message") or "", 300),
            }
        )
    return summary


def _gate_record_summary(record: ReviewRecord) -> dict[str, Any]:
    return {
        "review_id": record.id,
        "subject_type": record.subject_type.value,
        "subject_id": record.subject_id,
        "expected_version": record.expected_version,
        "gate": record.gate.value,
        "status": record.status.value,
        "mode": record.mode.value,
        "authoritative": record.authoritative,
        "verdict": record.verdict.value if record.verdict else None,
        "reason_code": _redact_text(record.reason_code, 120),
        "tags": [_redact_text(tag, 120) for tag in record.tags],
        "notes": _redact_text(record.notes, 500),
        "confidence": record.confidence,
        "reviewer": _redact_text(record.reviewer, 160),
        "agent_name": _redact_text(record.agent_name, 160),
        "model_name": _redact_text(record.model_name, 160),
        "needs_human_review": bool(record.evidence.get("needs_human_review"))
        if isinstance(record.evidence, Mapping)
        else False,
        "blocked": bool(record.evidence.get("blocked"))
        if isinstance(record.evidence, Mapping)
        else False,
        "checks": _check_summary(record),
        "created_at": record.created_at,
        "updated_at": record.updated_at,
    }


def _shadow_summary(record: ReviewRecord) -> dict[str, Any]:
    evidence = record.evidence if isinstance(record.evidence, Mapping) else {}
    checks = evidence.get("checks")
    sanitized_checks: list[dict[str, Any]] = []
    if isinstance(checks, list):
        for check in checks[:50]:
            if not isinstance(check, Mapping):
                continue
            sanitized_checks.append(
                {
                    "name": _redact_text(check.get("name"), 120),
                    "verdict": check.get("verdict"),
                    "reason": _redact_text(check.get("reason"), 400),
                    "reason_code": _redact_text(check.get("reason_code"), 120),
                    "timecode": _redact_text(check.get("timecode"), 64),
                    "confidence": check.get("confidence"),
                    "evidence": _safe_value(check.get("evidence")),
                }
            )
    return {
        "review_id": record.id,
        "shadow_only": True,
        "authoritative": False,
        "subject_type": record.subject_type.value,
        "subject_id": record.subject_id,
        "expected_version": record.expected_version,
        "gate": record.gate.value,
        "status": record.status.value,
        "suggested_verdict": record.verdict.value if record.verdict else None,
        "confidence": record.confidence,
        "summary": _redact_text(record.notes, 500),
        "reason_code": _redact_text(record.reason_code, 120),
        "tags": [_redact_text(tag, 120) for tag in record.tags],
        "provider": _redact_text(
            evidence.get("provider") or (record.reviewer or "").split("/")[0], 120
        ),
        "model": _redact_text(evidence.get("model") or record.model_name, 160),
        "model_snapshot": _redact_text(evidence.get("model_snapshot"), 200),
        "request_id": _redact_text(evidence.get("request_id"), 160),
        "checks": sanitized_checks,
        "created_at": record.created_at,
    }


def _gate_summary(
    records: list[ReviewRecord], gate: ReviewGate
) -> dict[str, Any]:
    gate_records = [record for record in records if record.gate is gate]
    by_status = _zero_status()
    by_verdict = _zero_verdicts()
    shadow_by_verdict = _zero_verdicts()
    authoritative = 0
    shadow_count = 0
    needs_human = 0
    blocked = 0
    for record in gate_records:
        by_status[record.status.value] = by_status.get(record.status.value, 0) + 1
        if record.status is ReviewStatus.SHADOW or not record.authoritative:
            shadow_count += 1
        else:
            authoritative += 1
        if record.verdict is not None:
            if record.authoritative:
                by_verdict[record.verdict.value] += 1
            else:
                shadow_by_verdict[record.verdict.value] += 1
        if isinstance(record.evidence, Mapping):
            if record.evidence.get("needs_human_review"):
                needs_human += 1
            if record.evidence.get("blocked"):
                blocked += 1
    latest = gate_records[-1] if gate_records else None
    latest_checks = _check_summary(latest) if latest else []
    return {
        "total": len(gate_records),
        "authoritative": authoritative,
        "shadow": shadow_count,
        "by_status": by_status,
        "by_verdict": by_verdict,
        "shadow_suggestions": shadow_by_verdict,
        "needs_human_review": needs_human,
        "blocked": blocked,
        "latest_review_id": latest.id if latest else None,
        "latest_verdict": (
            latest.verdict.value if latest and latest.verdict else None
        ),
        "latest_checks": latest_checks,
        "review_id": latest.id if latest else None,
        "verdict": latest.verdict.value if latest and latest.verdict else None,
        "checks": latest_checks,
        "records": [
            _gate_record_summary(record)
            for record in gate_records[-20:]
        ],
    }


def _enrich_cuts(db, episode_id: str, tables: set[str]) -> list[dict[str, Any]]:
    cut_columns = _table_columns(db, "episode_cut")
    select = ["id", "version", "status", "approved_by", "created_at"]
    for optional in ("render_ids_json", "tracks_json", "author_agent", "author_model"):
        if optional in cut_columns:
            select.append(optional)
    if "stale" in cut_columns:
        select.append("stale")
    if "stale_reason" in cut_columns:
        select.append("stale_reason")
    rows = db.execute(
        f"""SELECT {', '.join(select)}
            FROM episode_cut WHERE episode_id = ?
            ORDER BY COALESCE(version, 1) DESC, created_at DESC""",
        (episode_id,),
    ).fetchall()
    episode_tracks = None
    if "episode_tracks" in tables:
        row = db.execute(
            "SELECT tracks_json, version, updated_at FROM episode_tracks WHERE episode_id = ?",
            (episode_id,),
        ).fetchone()
        if row is not None:
            episode_tracks = {
                "tracks": _parse_json(row["tracks_json"], []),
                "version": row["version"],
                "updated_at": row["updated_at"],
            }
    cuts: list[dict[str, Any]] = []
    for row in rows:
        doc = dict(row)
        render_ids = _parse_json(doc.get("render_ids_json"), [])
        tracks = _parse_json(doc.get("tracks_json"), [])
        cut = {
            "id": doc["id"],
            "version": int(doc["version"] or 1),
            "status": doc["status"],
            "approved_by": doc.get("approved_by"),
            "created_at": doc.get("created_at"),
            "render_ids": render_ids if isinstance(render_ids, list) else [],
            "tracks": tracks if isinstance(tracks, list) else [],
        }
        if "author_agent" in doc:
            cut["author_agent"] = doc.get("author_agent")
        if "author_model" in doc:
            cut["author_model"] = doc.get("author_model")
        if "stale" in doc:
            cut["stale"] = bool(doc.get("stale"))
        if "stale_reason" in doc:
            cut["stale_reason"] = doc.get("stale_reason")
        if episode_tracks is not None and not cut["tracks"]:
            cut["effective_tracks"] = episode_tracks["tracks"]
        cuts.append(cut)
    return cuts


def _delivery_summary(
    db,
    episode_id: str,
    *,
    tables: set[str],
    episode_tracks: dict[str, Any] | None,
    cuts: list[dict[str, Any]],
    latest_cut: dict[str, Any] | None,
    q3_approved: bool,
) -> dict[str, Any]:
    artifacts: list[dict[str, Any]] = []
    receipts: list[dict[str, Any]] = []
    if "delivery_artifact" in tables:
        try:
            artifact_columns = {
                row[1] for row in db.execute("PRAGMA table_info(delivery_artifact)")
            }
            live_clause = (
                " AND deleted_at IS NULL" if "deleted_at" in artifact_columns else ""
            )
            rows = db.execute(
                """SELECT id, cut_id, cut_version, kind, version, sha256, size_bytes, created_at
                   FROM delivery_artifact WHERE episode_id = ?"""
                + live_clause
                + """
                   ORDER BY created_at DESC, id DESC LIMIT 100""",
                (episode_id,),
            ).fetchall()
            artifacts = [dict(row) for row in rows]
        except Exception:
            artifacts = []
    if "delivery_receipt" in tables:
        try:
            rows = db.execute(
                """SELECT id, cut_id, cut_version, version, created_at
                   FROM delivery_receipt WHERE episode_id = ?
                   ORDER BY created_at DESC, id DESC LIMIT 20""",
                (episode_id,),
            ).fetchall()
            receipts = [dict(row) for row in rows]
        except Exception:
            receipts = []
    latest_receipt = receipts[0] if receipts else None
    delivered = bool(
        latest_receipt
        and latest_cut
        and latest_receipt.get("cut_id") == latest_cut["id"]
        and int(latest_receipt.get("cut_version") or 0) == int(latest_cut["version"])
    )
    frozen_cut = next(
        (
            cut
            for cut in cuts
            if str(cut.get("status") or "").lower() in ("frozen", "approved")
        ),
        None,
    )
    return {
        "delivery_tables_present": bool(
            {"delivery_artifact", "delivery_receipt"} & tables
        ),
        "cut_frozen": bool(frozen_cut),
        "frozen_cut_id": frozen_cut["id"] if frozen_cut else None,
        "tracks": episode_tracks["tracks"]
        if episode_tracks
        else (latest_cut.get("tracks") if latest_cut else []),
        "tracks_version": episode_tracks["version"] if episode_tracks else None,
        "artifact_count": len(artifacts),
        "artifacts": artifacts,
        "receipt_count": len(receipts),
        "latest_receipt": latest_receipt,
        "delivered": delivered,
        "q3_approved": q3_approved,
        "delivery_blocked": not q3_approved,
    }


def _safe_episode_tracks(
    db, episode_id: str, tables: set[str]
) -> dict[str, Any] | None:
    if "episode_tracks" not in tables:
        return None
    try:
        row = db.execute(
            "SELECT tracks_json, version, updated_at FROM episode_tracks WHERE episode_id = ?",
            (episode_id,),
        ).fetchone()
    except Exception:
        return None
    if row is None:
        return None
    doc = dict(row)
    return {
        "tracks": _parse_json(doc.get("tracks_json"), []),
        "version": doc.get("version"),
        "updated_at": doc.get("updated_at"),
    }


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

    tables = _table_names(db)
    cuts = _enrich_cuts(db, episode_id, tables)
    episode_tracks = _safe_episode_tracks(db, episode_id, tables)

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
    records: list[ReviewRecord] = []
    pending_ids: list[str] = []

    for row in rows:
        record = repository.row_to_record(row)
        records.append(record)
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
        for record in records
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

    shadow_records = [
        record
        for record in records
        if record.status is ReviewStatus.SHADOW
        or record.mode is ReviewMode.VLM_SHADOW
        or not record.authoritative
    ]
    vlm_shadow = [_shadow_summary(record) for record in shadow_records]

    gate_details = {
        gate.value: _gate_summary(records, gate) for gate in ReviewGate
    }

    pending_by_gate = _zero_status()
    for gate in _GATE_VALUES:
        pending_by_gate[gate] = gate_details[gate]["by_status"]["pending"]

    rejected = [
        _gate_record_summary(record)
        for record in records
        if record.authoritative
        and record.status is ReviewStatus.DECIDED
        and record.verdict is ReviewVerdict.FAIL
    ]
    superseded_records = [
        record
        for record in records
        if record.status is ReviewStatus.SUPERSEDED
    ]

    # Human override of a VLM shadow suggestion for the same subject/gate.
    overrides: list[dict[str, Any]] = []
    for decided in records:
        if not (
            decided.authoritative
            and decided.status is ReviewStatus.DECIDED
            and decided.gate in (ReviewGate.Q2, ReviewGate.Q3)
        ):
            continue
        candidates = [
            shadow
            for shadow in shadow_records
            if shadow.gate is decided.gate
            and shadow.subject_type is decided.subject_type
            and shadow.subject_id == decided.subject_id
        ]
        if not candidates:
            continue
        latest_shadow = candidates[-1]
        if latest_shadow.verdict != decided.verdict:
            overrides.append(
                {
                    "subject_type": decided.subject_type.value,
                    "subject_id": decided.subject_id,
                    "gate": decided.gate.value,
                    "shadow_review_id": latest_shadow.id,
                    "shadow_suggested_verdict": (
                        latest_shadow.verdict.value if latest_shadow.verdict else None
                    ),
                    "human_verdict": decided.verdict.value if decided.verdict else None,
                    "human_review_id": decided.id,
                    "human_reviewer": _redact_text(decided.reviewer, 160),
                }
            )

    delivery_summary = _delivery_summary(
        db,
        episode_id,
        tables=tables,
        episode_tracks=episode_tracks,
        cuts=cuts,
        latest_cut=latest_cut,
        q3_approved=q3_approved,
    )
    delivery_summary["pending_reviews"] = len(pending_ids)
    delivery_summary["rejected_reviews"] = len(rejected)

    return {
        "schema_version": SCHEMA_VERSION,
        "episode_id": episode["id"],
        "series_id": episode["series_id"],
        "episode_status": episode["status"],
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "total_reviews": len(reviews),
        "pending_review_ids": pending_ids,
        "by_status": by_status,
        "by_mode": by_mode,
        "by_verdict": by_verdict,
        "shadow_by_verdict": shadow_by_verdict,
        "gates": gates,
        "gate_details": gate_details,
        "q0": gate_details["Q0"],
        "q1": gate_details["Q1"],
        "q1a": gate_details["Q1a"],
        "q2": gate_details["Q2"],
        "q3_summary": gate_details["Q3"],
        "auto_checks": {
            "Q0": gate_details["Q0"],
            "Q1": gate_details["Q1"],
            "Q1a": gate_details["Q1a"],
        },
        "vlm_shadow": vlm_shadow,
        "pending": {
            "count": len(pending_ids),
            "review_ids": pending_ids,
            "by_gate": pending_by_gate,
        },
        "rejected": {"count": len(rejected), "reviews": rejected},
        "overrides": overrides,
        "superseded": {
            "count": len(superseded_records),
            "review_ids": [record.id for record in superseded_records],
        },
        "cuts": cuts,
        "q3": {
            "latest_cut_id": latest_cut["id"] if latest_cut else None,
            "latest_cut_version": latest_cut["version"] if latest_cut else None,
            "approved": q3_approved,
            "delivery_blocked": not q3_approved,
        },
        "delivery_summary": delivery_summary,
        "reviews": reviews,
    }
