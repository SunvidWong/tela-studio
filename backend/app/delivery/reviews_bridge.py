"""Bridge to the Review Center (Q3) without hard-depending on ``app.reviews``.

Default behaviour reads the core ``review`` table (created by
``0001_initial.sql``) and tolerates the extra columns added by the W2 reviews
module (``status``, ``authoritative``, ``agent_name``, ``model_name`` ...).

Tests/other modules may inject a review querier instead of relying on the
database, via ``app.state.review_querier`` or ``app.state.review_store``:

* a callable ``querier(context) -> summary``, or an object with
  ``summary(context)`` / ``episode_summary(context)``, or an object with
  ``q3_verdict(context)`` / ``q3_status(context)`` returning the ``q3`` dict.

``context`` keys: ``episode_id``, ``series_id``, ``cut_id``, ``cut_version``,
``cut_ids``, ``render_ids``, ``prompt_ids``.

Expected summary keys (all optional except ``q3``)::

    {
      "q3": {
        "passed": bool,
        "verdict": "pass" | "fail" | "unsure" | "pass-flagged" | None,
        "expected_version": int | None,
        "current_version": int,
        "review_id": str | None,
        "reviewer": str | None,
        "reason": str | None,
        "version_matches": bool,
      },
      "records": [...],
      "reviewers": [...],
      "reject_count": int,
      "reject_count_cut": int,
      "unsure_count": int,
      "total": int,
      "by_gate": {...},
      "source": "injected",
    }
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .repo import col, list_cut_rows

PASS_VERDICTS = {"pass", "pass-flagged"}


def _json_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return [text]
        return parsed if isinstance(parsed, list) else [parsed]
    return [value]


def _review_columns(db) -> set[str]:
    return {row["name"] for row in db.execute("PRAGMA table_info(review)")}


def _row_to_record(row, columns: set[str]) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": row["id"],
        "subject_type": row["subject_type"],
        "subject_id": row["subject_id"],
        "expected_version": row["expected_version"],
        "gate": row["gate"],
        "verdict": (row["verdict"] or "").lower() if row["verdict"] else None,
        "reason": col(row, "reason"),
        "tags": _json_list(col(row, "tags")),
        "reviewer": col(row, "reviewer"),
        "confidence": col(row, "confidence"),
        "created_at": col(row, "created_at"),
    }
    for name in ("status", "mode", "authoritative", "agent_name", "model_name", "notes"):
        if name in columns and has_col(row, name):
            record[name] = col(row, name)
    return record


def has_col(row, name: str) -> bool:
    try:
        return name in row.keys()  # noqa: SIM118
    except AttributeError:
        return isinstance(row, Mapping) and name in row


def _episode_subject_ids(db, episode_id: str, cut_ids: list[str]) -> dict[str, list[str]]:
    render_ids = [
        row["id"]
        for row in db.execute(
            """SELECT r.id FROM render r JOIN shot s ON s.id=r.shot_id
               WHERE s.episode_id=?""",
            (episode_id,),
        )
    ]
    prompt_ids = [
        row["id"]
        for row in db.execute(
            """SELECT p.id FROM prompt_task p JOIN shot s ON s.id=p.shot_id
               WHERE s.episode_id=?""",
            (episode_id,),
        )
    ]
    return {"cut": cut_ids, "render": render_ids, "prompt": prompt_ids}


def _load_episode_reviews(db, episode_id: str, cut_ids: list[str]) -> list[dict[str, Any]]:
    columns = _review_columns(db)
    if not columns:
        return []
    ids = _episode_subject_ids(db, episode_id, cut_ids)
    filters: list[str] = []
    params: list[Any] = []
    for subject_type, values in ids.items():
        if not values:
            continue
        placeholders = ",".join("?" for _ in values)
        filters.append(f"(subject_type=? AND subject_id IN ({placeholders}))")
        params.append(subject_type)
        params.extend(values)
    if not filters:
        return []
    query = "SELECT rowid AS _rowid, * FROM review WHERE " + " OR ".join(filters)
    query += " ORDER BY created_at ASC, _rowid ASC"
    rows = db.execute(query, params).fetchall()
    return [_row_to_record(dict(row), columns) for row in rows]


def _is_authoritative(record: Mapping[str, Any]) -> bool:
    status = record.get("status")
    if status is not None and str(status).lower() in ("shadow", "superseded"):
        return False
    if (
        status is not None
        and str(status).lower() == "pending"
        and not record.get("verdict")
    ):
        return False
    authoritative = record.get("authoritative")
    return not (
        authoritative is not None and str(authoritative) in ("0", "False", "false")
    )


def core_review_summary(
    db, *, episode_id: str, series_id: str | None, cut_id: str | None, cut_version: int | None
) -> dict[str, Any]:
    cut_ids = [row["id"] for row in list_cut_rows(db, episode_id)]
    records = _load_episode_reviews(db, episode_id, cut_ids)
    authoritative = [record for record in records if _is_authoritative(record)]

    q3_candidates = [
        record
        for record in authoritative
        if record.get("subject_type") == "cut"
        and record.get("subject_id") == cut_id
        and record.get("gate") == "Q3"
    ]
    latest_q3 = q3_candidates[-1] if q3_candidates else None
    version_matches_candidates = [
        record
        for record in q3_candidates
        if cut_version is not None
        and int(record.get("expected_version") or 0) == int(cut_version)
    ]
    latest_matching = version_matches_candidates[-1] if version_matches_candidates else None
    verdict = latest_matching.get("verdict") if latest_matching else None
    passed = bool(latest_matching and verdict in PASS_VERDICTS)
    q3 = {
        "required_gate": "Q3",
        "passed": passed,
        "verdict": verdict,
        "latest_verdict_any_version": latest_q3.get("verdict") if latest_q3 else None,
        "latest_expected_version_any_version": latest_q3.get("expected_version") if latest_q3 else None,
        "expected_version": latest_matching.get("expected_version") if latest_matching else (
            latest_q3.get("expected_version") if latest_q3 else None
        ),
        "current_version": cut_version,
        "version_matches": bool(latest_matching),
        "review_id": latest_matching.get("id") if latest_matching else None,
        "reviewer": latest_matching.get("reviewer") if latest_matching else None,
        "reason": latest_matching.get("reason") if latest_matching else None,
        "created_at": latest_matching.get("created_at") if latest_matching else None,
        "accepted_verdicts": sorted(PASS_VERDICTS),
    }
    by_gate: dict[str, dict[str, int]] = {}
    for record in authoritative:
        gate = str(record.get("gate") or "?")
        bucket = by_gate.setdefault(
            gate,
            {"pass": 0, "fail": 0, "unsure": 0, "pass-flagged": 0, "other": 0},
        )
        verdict_name = record.get("verdict") or "other"
        bucket[verdict_name if verdict_name in bucket else "other"] += 1
    reviewers = sorted(
        {
            str(record.get("reviewer") or record.get("agent_name"))
            for record in authoritative
            if record.get("reviewer") or record.get("agent_name")
        }
    )
    return {
        "q3": q3,
        "records": records,
        "reviewers": reviewers,
        "reject_count": sum(1 for r in authoritative if r.get("verdict") == "fail"),
        "reject_count_cut": sum(
            1
            for r in authoritative
            if r.get("verdict") == "fail"
            and r.get("subject_type") == "cut"
            and r.get("subject_id") == cut_id
        ),
        "unsure_count": sum(
            1 for r in authoritative if r.get("verdict") == "unsure"
        ),
        "total": len(authoritative),
        "by_gate": by_gate,
        "source": "core.review",
    }


def _get_injected(app) -> Any:
    state = getattr(app, "state", None) if app is not None else None
    if state is None:
        return None
    return getattr(state, "review_querier", None) or getattr(state, "review_store", None)


def _normalize_q3(q3: Any, cut_version: int | None) -> dict[str, Any]:
    if not isinstance(q3, Mapping):
        q3 = {}
    result = dict(q3)
    verdict = result.get("verdict")
    if isinstance(verdict, str):
        verdict = verdict.lower()
        result["verdict"] = verdict
    if "passed" not in result:
        expected = result.get("expected_version")
        version_ok = (
            cut_version is None
            or expected is None
            or int(expected) == int(cut_version)
        )
        result["passed"] = bool(verdict in PASS_VERDICTS and version_ok)
    result.setdefault("required_gate", "Q3")
    result.setdefault("current_version", cut_version)
    result.setdefault("accepted_verdicts", sorted(PASS_VERDICTS))
    return result


def _normalize_summary(raw: Any, cut_version: int | None, source: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raw = {"q3": raw}
    records = list(raw.get("records") or [])
    summary = dict(raw)
    summary["q3"] = _normalize_q3(raw.get("q3"), cut_version)
    summary["records"] = records
    summary["reviewers"] = list(raw.get("reviewers") or [])
    summary["reject_count"] = int(raw.get("reject_count", 0) or 0)
    summary["reject_count_cut"] = int(
        raw.get("reject_count_cut", raw.get("cut_reject_count", 0)) or 0
    )
    summary["unsure_count"] = int(raw.get("unsure_count", 0) or 0)
    summary["total"] = int(raw.get("total", len(records)) or 0)
    summary["by_gate"] = dict(raw.get("by_gate") or {})
    summary["source"] = source
    return summary


def collect_review_summary(request, db, ep_row, cut_row) -> dict[str, Any]:
    episode_id = ep_row["id"]
    series_id = ep_row["series_id"]
    cut_id = cut_row["id"] if cut_row is not None else None
    cut_version = int(cut_row["version"] or 1) if cut_row is not None else None
    cut_ids = [row["id"] for row in list_cut_rows(db, episode_id)]
    ids = _episode_subject_ids(db, episode_id, cut_ids)
    context = {
        "episode_id": episode_id,
        "series_id": series_id,
        "cut_id": cut_id,
        "cut_version": cut_version,
        "cut_ids": cut_ids,
        "render_ids": ids["render"],
        "prompt_ids": ids["prompt"],
    }
    injected = _get_injected(getattr(request, "app", None) if request is not None else None)
    if injected is not None:
        if hasattr(injected, "summary") and callable(injected.summary):
            raw = injected.summary(context)
        elif hasattr(injected, "episode_summary") and callable(injected.episode_summary):
            raw = injected.episode_summary(context)
        elif callable(injected):
            raw = injected(context)
        elif hasattr(injected, "q3_verdict") and callable(injected.q3_verdict):
            raw = {"q3": injected.q3_verdict(context)}
        elif hasattr(injected, "q3_status") and callable(injected.q3_status):
            raw = {"q3": injected.q3_status(context)}
        else:
            raw = None
        if raw is not None:
            return _normalize_summary(raw, cut_version, "injected")
    return core_review_summary(
        db,
        episode_id=episode_id,
        series_id=series_id,
        cut_id=cut_id,
        cut_version=cut_version,
    )
