"""Pre-render Q0 prompt gate wiring for ``POST /shots/{id}/render``.

The Q0 rule gate lives in :mod:`app.reviews.q0`.  This module is the minimal
pre-check used by the generation router whenever the shot has a pipeline
prompt work order as its latest prompt source.  Legacy core prompt tasks
(without work-order metadata) and free renders keep their existing semantics.

Tests can inject a fake gate with ``app.state.render_prompt_gate``; it is
called with ``prompt_task``/``shot_id``/``request``/``user`` keyword arguments
and may return a :class:`GateCheckReport`, a dict with ``passed``/``blocked``/
``problems``/``review_id``, or raise an ``Error`` directly.  Returning
``None`` falls back to the default Q0 gate.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from app.core.errors import Error
from app.reviews import migrations as review_migrations
from app.reviews import q0 as q0_module
from app.reviews.models import GateCheckReport


def _loads_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (str, bytes, bytearray)):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return None
        return dict(parsed) if isinstance(parsed, Mapping) else None
    return None


def _problems_from_checks(checks: list[Any]) -> list[str]:
    problems: list[str] = []
    for check in checks or []:
        if isinstance(check, Mapping):
            status = check.get("status")
            name = check.get("name", "check")
            message = check.get("message") or status
        else:
            status = getattr(getattr(check, "status", None), "value", getattr(check, "status", None))
            name = getattr(check, "name", "check")
            message = getattr(check, "message", None) or status
        if status == "fail":
            problems.append(f"{name}: {message}")
    return problems


def _report_problems(report: GateCheckReport) -> list[str]:
    return _problems_from_checks(list(report.checks))


def _is_work_order(row: Mapping[str, Any]) -> bool:
    if row.get("source") == "h3-prompt-writing":
        return True
    payload = _loads_dict(row.get("payload_json"))
    if payload and ("rules" in payload or "timeline" in payload):
        return True
    validation = _loads_dict(row.get("validation_json"))
    return bool(validation and validation.get("requirements"))


def _latest_prompt_row(database, shot_id: str) -> dict[str, Any] | None:
    with database.connect() as db:
        row = db.execute(
            """SELECT p.*, s.episode_id AS episode_id, e.series_id AS series_id
               FROM prompt_task p
               JOIN shot s ON s.id = p.shot_id
               JOIN episode e ON e.id = s.episode_id
               WHERE p.shot_id = ? AND p.prompt IS NOT NULL
                 AND TRIM(p.prompt) <> ''
               ORDER BY p.rowid DESC LIMIT 1""",
            (shot_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def _raise_blocked(
    prompt_id: str,
    *,
    problems: list[str],
    review_id: str | None = None,
    checks: list[Any] | None = None,
) -> None:
    details: dict[str, Any] = {
        "prompt_id": prompt_id,
        "problems": problems or ["Q0 prompt gate blocked rendering"],
    }
    if review_id:
        details["review_id"] = review_id
    if checks:
        details["checks"] = checks
    raise Error("q0_blocked", 409, **details)


def _existing_q0_row(database, prompt_id: str, expected_version: int):
    review_migrations.ensure_schema(database)
    with database.connect() as db:
        return db.execute(
            """SELECT * FROM review
               WHERE subject_type = 'prompt' AND subject_id = ? AND gate = 'Q0'
                 AND expected_version = ?
               ORDER BY rowid DESC LIMIT 1""",
            (prompt_id, expected_version),
        ).fetchone()


def _default_gate(request, prompt_row: Mapping[str, Any]) -> dict[str, Any]:
    database = request.app.state.db
    prompt_id = str(prompt_row["id"])
    expected_version = int(prompt_row.get("expected_version") or 1)
    existing = _existing_q0_row(database, prompt_id, expected_version)
    if existing is not None:
        verdict = existing["verdict"]
        if verdict == "pass":
            return {"passed": True, "blocked": False, "review_id": existing["id"]}
        evidence = _loads_dict(existing["evidence_json"]) or {}
        problems = _problems_from_checks(evidence.get("checks") or [])
        _raise_blocked(
            prompt_id,
            problems=problems,
            review_id=existing["id"],
            checks=evidence.get("checks") or [],
        )

    validation = _loads_dict(prompt_row.get("validation_json")) or {}
    requirements = validation.get("requirements")
    if not isinstance(requirements, Mapping):
        requirements = {}
    end_seconds = requirements.get("timeline_end_seconds")
    if not isinstance(end_seconds, (int, float)) or isinstance(end_seconds, bool):
        payload = _loads_dict(prompt_row.get("payload_json")) or {}
        timeline = payload.get("timeline") if isinstance(payload.get("timeline"), Mapping) else {}
        end_seconds = timeline.get("seconds")
    gate_kwargs: dict[str, Any] = {}
    if isinstance(end_seconds, (int, float)) and not isinstance(end_seconds, bool) and end_seconds > 0:
        gate_kwargs["end_seconds"] = float(end_seconds)
    fields = requirements.get("fields")
    if isinstance(fields, (list, tuple)) and fields and all(
        isinstance(item, str) and item.strip() for item in fields
    ):
        gate_kwargs["required_fields"] = tuple(fields)
    # Check first without writing so a passing render pre-check does not add
    # duplicate Q0 rows; failed gates are persisted as Q0 review records.
    report = q0_module.run_q0_gate(
        database, prompt_id, record=False, **gate_kwargs
    )
    if report.blocked or not report.passed:
        recorded = q0_module.run_q0_gate(
            database, prompt_id, record=True, **gate_kwargs
        )
        _raise_blocked(
            prompt_id,
            problems=_report_problems(recorded),
            review_id=recorded.review_id,
            checks=[check.model_dump(mode="json") for check in recorded.checks],
        )
    return {
        "passed": True,
        "blocked": False,
        "review_id": None,
    }


def _apply_hook_result(result: Any, prompt_id: str) -> None:
    if result is None:
        return
    if isinstance(result, GateCheckReport):
        if result.blocked or not result.passed:
            _raise_blocked(
                prompt_id,
                problems=_report_problems(result),
                review_id=result.review_id,
                checks=[check.model_dump(mode="json") for check in result.checks],
            )
        return
    if isinstance(result, Mapping):
        passed = result.get("passed")
        blocked = result.get("blocked")
        if blocked is True or passed is False:
            problems = result.get("problems")
            if not isinstance(problems, list):
                problems = _problems_from_checks(result.get("checks") or [])
            _raise_blocked(
                prompt_id,
                problems=[str(item) for item in problems],
                review_id=result.get("review_id"),
                checks=result.get("checks"),
            )
        return
    if result is False:
        _raise_blocked(prompt_id, problems=["Q0 prompt gate blocked rendering"])


def enforce_render_prompt_gate(request, user, shot_id: str, body) -> None:
    """Enforce the Q0 gate before a shot render is submitted.

    Legacy core prompt tasks that are not pipeline work orders are skipped
    (so existing generation flows keep working).  When a pipeline work order
    is the latest prompt source, a blocked Q0 state returns HTTP 409
    ``q0_blocked`` with the check problems.
    """

    database = request.app.state.db
    prompt_row = _latest_prompt_row(database, shot_id)
    if prompt_row is None:
        return  # generation service will raise prompt_required
    user.check(prompt_row.get("series_id"))
    if not _is_work_order(prompt_row):
        return

    hook = getattr(request.app.state, "render_prompt_gate", None)
    if hook is not None:
        result = hook(
            request=request,
            shot_id=shot_id,
            prompt_task=prompt_row,
            user=user,
            body=body,
        )
        if result is not None:
            _apply_hook_result(result, str(prompt_row["id"]))
            return
    result = _default_gate(request, prompt_row)
    _apply_hook_result(result, str(prompt_row["id"]))


__all__ = ["enforce_render_prompt_gate"]
