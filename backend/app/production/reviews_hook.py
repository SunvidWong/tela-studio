"""Tolerant bridge from produce to the merged reviews automation module.

Reviews owns the automatic Q0/Q1/Q1a/Q2 creation (``app.reviews.automation``)
and the VLM shadow runner. Produce only calls those public helpers and never
duplicates their rows: every helper here is idempotent and swallows automation
errors into structured stage notes so one failed probe cannot fail the API.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from ..core.errors import Error
from ..reviews import automation as reviews_automation
from ..reviews import q0 as q0_module


def _loads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _render_id_from_row(row: Mapping[str, Any] | None) -> str | None:
    if not isinstance(row, Mapping):
        return None
    return row.get("id")


def ensure_prompt_q0(database, prompt_id: str) -> dict[str, Any]:
    """Idempotently record the Q0 review for a submitted prompt."""

    try:
        result = reviews_automation.ensure_q0_review(database, prompt_id)
    except Exception as exc:  # noqa: BLE001 - fallback keeps produce resilient
        result = {"status": "error", "created": False, "error": type(exc).__name__}
    if not isinstance(result, dict):
        result = {"status": "ok", "created": False, "raw": str(result)[:200]}
    if result.get("skipped"):
        # Legacy prompt without validation metadata: record the gate directly so
        # the production review stage still has a durable Q0 row (same as the
        # previous MVP behaviour) instead of silently skipping it.
        try:
            report = q0_module.run_q0_gate(database, prompt_id, record=True)
            result = {
                "gate": "Q0",
                "subject_type": "prompt",
                "subject_id": prompt_id,
                "expected_version": report.expected_version,
                "review_id": report.review_id,
                "status": "decided",
                "verdict": str(report.verdict),
                "blocked": bool(report.blocked),
                "created": True,
                "skipped": False,
                "problems": [
                    check.message
                    for check in report.checks
                    if getattr(getattr(check, "status", None), "value", check.status)
                    == "fail"
                ],
            }
        except Exception as exc:  # noqa: BLE001
            result = {
                "status": "error",
                "created": False,
                "error": type(exc).__name__,
                "message": str(exc)[:300],
            }
    return result


def resolve_vlm_shadow(request, auto_vlm_shadow: bool) -> tuple[Any | None, dict[str, Any]]:
    """Return ``(runner, note)`` for optional produce-driven VLM shadow."""

    if not auto_vlm_shadow:
        return None, {"status": "not_run", "reason": "auto_vlm_shadow_false", "shadow": True}
    state = request.app.state
    runner = getattr(state, "vlm_runner", None)
    if runner is None:
        return None, {"status": "skipped", "reason": "vlm_runner_unavailable", "shadow": True}
    configured = getattr(runner, "is_configured", None)
    if callable(configured):
        try:
            ok = bool(configured())
        except Exception as exc:  # noqa: BLE001
            return None, {
                "status": "skipped",
                "reason": "vlm_configuration_error",
                "error": type(exc).__name__,
                "shadow": True,
            }
        if not ok:
            return None, {"status": "skipped", "reason": "vlm_not_configured", "shadow": True}
    return runner, {"status": "requested", "shadow": True}


def _update_q2_shadow_note(
    database, render_id: str, version: int, note: Mapping[str, Any]
) -> None:
    """Persist a shadow error note on the pending Q2 evidence (tolerant)."""

    try:
        with database.write() as db:
            row = db.execute(
                """SELECT id, evidence_json FROM review
                   WHERE subject_type='render' AND subject_id=? AND gate='Q2'
                     AND expected_version=? AND status <> 'shadow'
                   ORDER BY rowid DESC LIMIT 1""",
                (render_id, int(version)),
            ).fetchone()
            if row is None:
                return
            evidence = _loads(row["evidence_json"], {})
            if not isinstance(evidence, dict):
                evidence = {}
            evidence["vlm_shadow"] = dict(note)
            db.execute(
                "UPDATE review SET evidence_json=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (json.dumps(evidence, ensure_ascii=False), row["id"]),
            )
    except Exception:  # noqa: BLE001 - shadow notes must never fail produce
        return


def _existing_shadow_review(database, render_id: str, version: int) -> str | None:
    with database.connect() as db:
        row = db.execute(
            """SELECT id FROM review
               WHERE subject_type='render' AND subject_id=? AND gate='Q2'
                 AND expected_version=? AND status='shadow'
               ORDER BY rowid DESC LIMIT 1""",
            (render_id, int(version)),
        ).fetchone()
    return row["id"] if row is not None else None


def _q2_evidence_shadow_state(database, render_id: str, version: int) -> dict[str, Any] | None:
    with database.connect() as db:
        row = db.execute(
            """SELECT evidence_json FROM review
               WHERE subject_type='render' AND subject_id=? AND gate='Q2'
                 AND expected_version=? AND status <> 'shadow'
               ORDER BY rowid DESC LIMIT 1""",
            (render_id, int(version)),
        ).fetchone()
    if row is None:
        return None
    evidence = _loads(row["evidence_json"], {})
    if isinstance(evidence, Mapping) and isinstance(evidence.get("vlm_shadow"), Mapping):
        return dict(evidence["vlm_shadow"])
    return None


def create_render_reviews(
    database,
    render_id: str,
    *,
    request,
    production_id: str,
    auto_vlm_shadow: bool,
    vlm_note: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Create/reuse Q0/Q1/Q1a/Q2 for one render through reviews automation."""

    state = request.app.state
    runner, resolved_note = resolve_vlm_shadow(request, auto_vlm_shadow)
    note = dict(vlm_note or resolved_note)
    # Do not run the shadow twice when the generation hook (or an earlier
    # produce run) already attached one to this render version.
    with database.connect() as db:
        row = db.execute(
            "SELECT version FROM gen_render WHERE id=?", (render_id,)
        ).fetchone()
    version = int(row["version"] or 1) if row is not None else 1
    existing_shadow = _existing_shadow_review(database, render_id, version)
    evidence_shadow = _q2_evidence_shadow_state(database, render_id, version)
    if runner is not None and (
        existing_shadow is not None
        or (evidence_shadow and evidence_shadow.get("status") == "recorded")
    ):
        note = {
            "status": "existing",
            "reason": "vlm_shadow_already_recorded",
            "review_id": existing_shadow,
            "shadow": True,
        }
        runner = None

    video_probe = getattr(state, "reviews_video_probe", None) or getattr(
        state, "video_probe", None
    )
    audio_probe = getattr(state, "reviews_audio_probe", None) or getattr(
        state, "audio_probe", None
    )
    settings = getattr(state, "settings", None)
    data_root = getattr(settings, "data_root", None)
    kwargs = {
        "video_probe": video_probe,
        "audio_probe": audio_probe,
        "vlm_runner": runner,
        "run_vlm_shadow": bool(runner is not None),
        "data_root": data_root,
        "shadow_context": {"production_id": production_id, "source": "produce"},
        "ensure_q0": True,
    }
    try:
        summary = reviews_automation.create_render_reviews(
            database, render_id, **kwargs
        )
    except Exception as exc:  # noqa: BLE001 - shadow errors must not lose Q0/Q1/Q1a/Q2
        if kwargs.get("run_vlm_shadow"):
            error_note = {
                "status": "error",
                "shadow": True,
                "code": "vlm_failed",
                "detail_code": getattr(exc, "code", None),
                "message": f"{type(exc).__name__}: {str(exc)[:200]}",
            }
            try:
                retry_kwargs = {
                    **kwargs,
                    "vlm_runner": None,
                    "run_vlm_shadow": False,
                }
                summary = reviews_automation.create_render_reviews(
                    database, render_id, **retry_kwargs
                )
                summary = dict(summary)
                summary["vlm_shadow"] = error_note
                summary["vlm_shadow_error"] = error_note
                _update_q2_shadow_note(database, render_id, version, error_note)
                return summary
            except Exception as retry_exc:  # noqa: BLE001
                return {
                    "render_id": render_id,
                    "render_version": version,
                    "status": "failed",
                    "error": {
                        "code": "review_automation_failed",
                        "message": f"{type(retry_exc).__name__}: {str(retry_exc)[:200]}",
                    },
                    "q0": None,
                    "q1": None,
                    "q1a": None,
                    "q2": None,
                    "vlm_shadow": error_note,
                }
        return {
            "render_id": render_id,
            "render_version": version,
            "status": "failed",
            "error": {
                "code": "review_automation_failed",
                "message": f"{type(exc).__name__}: {str(exc)[:300]}",
            },
            "q0": None,
            "q1": None,
            "q1a": None,
            "q2": None,
            "vlm_shadow": note,
        }
    summary = dict(summary)
    summary.setdefault("vlm_shadow", note)
    if note.get("status") == "existing" or (
        note.get("status") in ("skipped", "not_run")
        and isinstance(summary.get("vlm_shadow"), Mapping)
        and summary["vlm_shadow"].get("status") == "not_run"
    ):
        summary["vlm_shadow"] = dict(note)
    return summary


def review_id_of(document: Any) -> str | None:
    if not isinstance(document, Mapping):
        return None
    value = document.get("review_id")
    if isinstance(value, str) and value:
        return value
    # Some automation summaries nest the id under q2/review.
    review = document.get("review")
    if isinstance(review, Mapping) and isinstance(review.get("id"), str):
        return review["id"]
    return None


__all__ = [
    "create_render_reviews",
    "ensure_prompt_q0",
    "resolve_vlm_shadow",
    "review_id_of",
]
