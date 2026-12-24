"""Automatic Q0/Q1/Q1a/Q2 review creation (plan v4.7).

Service functions used by the generation completion hook and the production
flow:

* ``ensure_q0_review`` - idempotently record the Q0 prompt gate result when
  the prompt submission already carries a Q0/validation result (or structure
  problems). Legacy prompts without validation metadata are skipped.
* ``create_render_reviews`` - after a render succeeds, record Q1 technical
  video checks (ffprobe based by default, injectable), Q1a audio technical
  checks (``app.audio.qa.check_audio_q1a`` with an injectable probe), and open
  (reuse) the pending manual Q2 content review row. Optionally attaches a
  shadow-only VLM suggestion; shadow evidence never changes the pending Q2
  row or its verdict.
* ``on_render_succeeded`` - safe wrapper called by the generation runtime;
  failures are logged/recorded as an event and never fail the render job.

Everything here is idempotent per render version. New render versions get new
review rows; stale pending reviews for superseded render versions are marked
``superseded`` while old rows are preserved.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import Any

from ..audio.qa import AudioProbe, FfmpegAudioProbe
from ..core import events
from ..core.errors import Error
from ..prompts import shot_qa as shot_qa_template
from . import migrations, repository, vlm
from .media import find_binary
from .models import (
    CheckItem,
    CheckStatus,
    GateCheckReport,
    ReviewGate,
    ReviewVerdict,
    SubjectType,
    verdict_from_checks,
)
from .q0 import run_q0_gate
from .q1 import (
    FfmpegVideoProbe,
    FfprobeVideoProbe,
    Q1Config,
    UnavailableVideoProbe,
    VideoProbe,
    check_video_q1,
)
from .q1a import evaluate_q1a
from .vlm import VlmProviderRunner
from .vlm_runner import DEFAULT_Q2_CHECKLIST, LazyVlmRunner

logger = logging.getLogger(__name__)

AUTOMATION_AGENT = "system:automation"


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _loads(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _table_exists(db, name: str) -> bool:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _render_info(db, render_id: str) -> dict[str, Any] | None:
    """Read render metadata from ``gen_render`` (preferred) or core ``render``."""

    gen_row = None
    if _table_exists(db, "gen_render"):
        gen_row = db.execute(
            "SELECT * FROM gen_render WHERE id=?", (render_id,)
        ).fetchone()
    core_row = db.execute(
        "SELECT * FROM render WHERE id=?", (render_id,)
    ).fetchone()
    if gen_row is None and core_row is None:
        return None
    info: dict[str, Any] = {}
    if core_row is not None:
        core = dict(core_row)
        info.update(
            {
                "id": core.get("id"),
                "shot_id": core.get("shot_id"),
                "prompt_id": core.get("prompt_id"),
                "version": int(core.get("version") or 1),
                "path": core.get("path"),
                "status": core.get("status"),
                "type": "video",
                "series_id": None,
                "audio_mode": None,
                "audio_path": None,
                "stale": core.get("status") == "stale",
            }
        )
    if gen_row is not None:
        gen = dict(gen_row)
        info.update(
            {
                "id": gen.get("id"),
                "shot_id": gen.get("shot_id") or info.get("shot_id"),
                "version": int(gen.get("version") or info.get("version") or 1),
                "path": gen.get("output_path") or info.get("path"),
                "status": gen.get("status") or info.get("status"),
                "type": gen.get("type") or info.get("type") or "video",
                "series_id": gen.get("series_id"),
                "audio_mode": gen.get("audio_mode"),
                "audio_path": gen.get("audio_path"),
                "stale": bool(gen.get("stale")),
                "prompt": gen.get("prompt"),
                "frames": gen.get("frames"),
                "fps": gen.get("fps"),
            }
        )
    if not info.get("series_id") and info.get("shot_id"):
        row = db.execute(
            """SELECT ep.series_id AS series_id
               FROM shot s JOIN episode ep ON ep.id = s.episode_id
               WHERE s.id = ?""",
            (info["shot_id"],),
        ).fetchone()
        if row is not None:
            info["series_id"] = row["series_id"]
    if not info.get("prompt_id") and info.get("shot_id"):
        row = db.execute(
            """SELECT id FROM prompt_task
               WHERE shot_id = ? AND (prompt IS NOT NULL AND prompt <> ''
                     OR validation_json IS NOT NULL)
               ORDER BY rowid DESC LIMIT 1""",
            (info["shot_id"],),
        ).fetchone()
        if row is not None:
            info["prompt_id"] = row["id"]
    return info


def _existing_review(
    db,
    *,
    subject_type: str,
    subject_id: str,
    gate: str,
    version: int,
    include_shadow: bool = False,
):
    sql = """SELECT * FROM review
             WHERE subject_type = ? AND subject_id = ? AND gate = ?
               AND expected_version = ?"""
    if not include_shadow:
        sql += " AND status <> 'shadow'"
    sql += " ORDER BY rowid DESC LIMIT 1"
    return db.execute(sql, (subject_type, subject_id, gate, int(version))).fetchone()


# ---------------------------------------------------------------------------
# Q0 alignment
# ---------------------------------------------------------------------------


def _validation_problems(validation: Any) -> list[str]:
    document = _loads(validation, None)
    if not isinstance(document, Mapping):
        return []
    problems: list[str] = []

    def add(values: Any) -> None:
        if isinstance(values, list):
            for item in values:
                text = str(item).strip()
                if text and text not in problems:
                    problems.append(text)
        elif isinstance(values, str) and values.strip():
            if values.strip() not in problems:
                problems.append(values.strip())

    add(document.get("problems"))
    add(document.get("errors"))
    add(document.get("structure_problems"))
    structure = document.get("structure")
    if isinstance(structure, Mapping):
        add(structure.get("problems"))
        if structure.get("valid") is False and not problems:
            problems.append("structure validation failed")
    q0_doc = document.get("q0")
    if isinstance(q0_doc, Mapping):
        add(q0_doc.get("problems"))
        if q0_doc.get("verdict") == "fail" and not problems:
            problems.append("Q0 validation failed")
    return problems


def _validation_has_result(validation: Any) -> bool:
    document = _loads(validation, None)
    if not isinstance(document, Mapping):
        return False
    if document.get("problems"):
        return True
    structure = document.get("structure")
    q0_doc = document.get("q0")
    return isinstance(structure, Mapping) or isinstance(q0_doc, Mapping)


def _pending_reviews_for_version(
    db, subject_type: str, subject_id: str, version: int, status: str = "pending"
):
    return db.execute(
        """SELECT * FROM review
           WHERE subject_type = ? AND subject_id = ? AND expected_version = ?
             AND status = ?""",
        (subject_type, subject_id, int(version), status),
    ).fetchall()


def ensure_q0_review(
    database,
    prompt_task_id: str | None = None,
    *,
    prompt_id: str | None = None,
    subject_id: str | None = None,
    validation_json: Any = None,
    series_audio_policy: str | None = None,
    voice_consent_ok: bool | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Idempotently record a Q0 review row from prompt submission metadata.

    A Q0 row is created when the prompt task already carries a validation/Q0
    result (``validation_json`` written by core submission / pipeline
    validation) or structure problems. Prompts without validation metadata
    (legacy tasks) are left untouched unless ``force=True``.
    """

    migrations.ensure_schema(database)
    subject_id = prompt_task_id or prompt_id or subject_id
    if not subject_id:
        raise Error("invalid_input", 422, field="prompt_id")
    with database.connect() as db:
        row = db.execute(
            "SELECT * FROM prompt_task WHERE id = ?", (subject_id,)
        ).fetchone()
        if row is None:
            raise Error("not_found", 404, subject_type="prompt", subject_id=subject_id)
        row_doc = dict(row)
        version = int(row_doc.get("expected_version") or 1)
        existing = _existing_review(
            db,
            subject_type="prompt",
            subject_id=subject_id,
            gate="Q0",
            version=version,
        )
        if existing is not None:
            record = repository.row_to_record(existing)
            return {
                "gate": "Q0",
                "subject_type": "prompt",
                "subject_id": subject_id,
                "expected_version": version,
                "review_id": record.id,
                "status": record.status.value,
                "verdict": record.verdict.value if record.verdict else None,
                "blocked": bool(record.evidence.get("blocked")),
                "created": False,
                "skipped": False,
                "problems": [
                    check.get("message")
                    for check in record.evidence.get("checks", [])
                    if isinstance(check, Mapping) and check.get("status") == "fail"
                ],
            }
    raw_validation = (
        validation_json
        if validation_json is not None
        else row_doc.get("validation_json")
    )
    if not _validation_has_result(raw_validation) and not force:
        return {
            "gate": "Q0",
            "subject_type": "prompt",
            "subject_id": subject_id,
            "expected_version": version,
            "review_id": None,
            "status": "skipped",
            "verdict": None,
            "blocked": False,
            "created": False,
            "skipped": True,
            "reason": "no validation/Q0 result on prompt task",
        }
    problems = _validation_problems(raw_validation)
    validator = (lambda _prompt: list(problems)) if problems else None
    report = run_q0_gate(
        database,
        subject_id,
        record=True,
        series_audio_policy=series_audio_policy,
        voice_consent_ok=voice_consent_ok,
        structure_validator=validator,
    )
    return {
        "gate": "Q0",
        "subject_type": "prompt",
        "subject_id": subject_id,
        "expected_version": report.expected_version,
        "review_id": report.review_id,
        "status": "decided",
        "verdict": report.verdict.value,
        "blocked": bool(report.blocked),
        "created": True,
        "skipped": False,
        "problems": [
            check.message for check in report.checks if check.status is CheckStatus.FAIL
        ],
    }


# ---------------------------------------------------------------------------
# Render Q1 / Q1a / Q2 automation
# ---------------------------------------------------------------------------


def _unsure_report(
    gate: ReviewGate,
    *,
    name: str,
    message: str,
    measured: Any = None,
    threshold: Any = None,
    evidence: dict[str, Any] | None = None,
) -> GateCheckReport:
    check = CheckItem(
        name=name,
        status=CheckStatus.UNSURE,
        measured=measured,
        threshold=threshold,
        message=message[:500],
    )
    return GateCheckReport(
        gate=gate,
        verdict=ReviewVerdict.UNSURE,
        passed=False,
        blocked=False,
        needs_human_review=True,
        checks=[check],
        evidence=dict(evidence or {}),
    )


def _record_auto_gate(
    database,
    *,
    subject_id: str,
    version: int,
    gate: ReviewGate,
    report: GateCheckReport,
    reviewer: str,
    needs_human_review: bool | None = None,
) -> dict[str, Any]:
    with database.write() as db:
        existing = _existing_review(
            db,
            subject_type="render",
            subject_id=subject_id,
            gate=gate.value,
            version=version,
        )
        if existing is not None:
            record = repository.row_to_record(existing)
            return {
                "gate": gate.value,
                "status": "existing",
                "review_id": record.id,
                "created": False,
                "verdict": record.verdict.value if record.verdict else None,
                "checks": record.evidence.get("checks", []),
            }
        stored = repository.record_auto_review(
            db,
            subject_type=SubjectType.RENDER,
            subject_id=subject_id,
            expected_version=version,
            gate=gate,
            checks=report.checks,
            verdict=report.verdict,
            evidence=report.evidence,
            needs_human_review=(
                report.needs_human_review
                if needs_human_review is None
                else needs_human_review
            ),
            blocked=False,
            reviewer=reviewer,
        )
    return {
        "gate": gate.value,
        "status": "recorded",
        "review_id": stored.id,
        "created": True,
        "verdict": stored.verdict.value if stored.verdict else None,
        "checks": stored.evidence.get("checks", []),
    }


def _run_q1(
    database,
    info: Mapping[str, Any],
    *,
    video_probe: VideoProbe | None,
    data_root: str | os.PathLike[str] | None,
    video_config: Q1Config | None,
) -> dict[str, Any]:
    render_id = info["id"]
    version = int(info["version"])
    path = info.get("path")
    probe: VideoProbe
    if video_probe is not None:
        probe = video_probe
    elif path:
        probe = FfprobeVideoProbe(allowed_root=data_root or None)
    else:
        probe = UnavailableVideoProbe()
    report = check_video_q1(
        str(path or ""), probe=probe, config=video_config
    )
    report.evidence = {
        **dict(report.evidence),
        "render_id": render_id,
        "render_version": version,
        "render_type": info.get("type"),
        "automation": "render_succeeded",
    }
    return _record_auto_gate(
        database,
        subject_id=render_id,
        version=version,
        gate=ReviewGate.Q1,
        report=report,
        reviewer="auto:q1",
    )


def _default_audio_probe() -> FfmpegAudioProbe:
    return FfmpegAudioProbe(
        find_binary("ffmpeg", env_var="TELA_FFMPEG") or "ffmpeg",
        find_binary("ffprobe", env_var="TELA_FFPROBE") or "ffprobe",
    )


def _run_q1a(
    database,
    info: Mapping[str, Any],
    *,
    audio_probe: AudioProbe | None,
) -> dict[str, Any]:
    render_id = info["id"]
    version = int(info["version"])
    render_type = str(info.get("type") or "video")
    audio_mode = info.get("audio_mode")
    path = info.get("path")
    audio_path = info.get("audio_path")
    target = audio_path if audio_mode == "path" and audio_path else path
    if render_type == "first_frame" or audio_mode == "none" or not target:
        report = _unsure_report(
            ReviewGate.Q1A,
            name="audio_stream",
            message=(
                "no audio track expected for this render; Q1a audio checks are unsure"
            ),
            measured=False,
            threshold="audio stream present",
            evidence={
                "path": str(target) if target else None,
                "technical_only": True,
                "listening_pronunciation_auto_reject": False,
                "skipped_reason": (
                    "first_frame"
                    if render_type == "first_frame"
                    else "audio_mode_none"
                    if audio_mode == "none"
                    else "no_audio_path"
                ),
            },
        )
    else:
        probe = audio_probe if audio_probe is not None else _default_audio_probe()
        try:
            report = evaluate_q1a(str(target), probe=probe)
            if any(
                check.name == "audio_stream"
                and check.status is CheckStatus.FAIL
                and check.measured is False
                for check in report.checks
            ):
                # Missing audio track is not an auto-reject: record unsure and
                # let Q2/human follow-up decide.
                checks = [
                    (
                        check.model_copy(
                            update={
                                "status": CheckStatus.UNSURE,
                                "message": (
                                    check.message
                                    + " (no audio track; recorded as unsure, non-blocking)"
                                )[:500],
                            }
                        )
                        if check.name == "audio_stream"
                        and check.status is CheckStatus.FAIL
                        and check.measured is False
                        else check
                    )
                    for check in report.checks
                ]
                verdict = verdict_from_checks(checks)
                report = GateCheckReport(
                    gate=ReviewGate.Q1A,
                    verdict=verdict,
                    passed=verdict is ReviewVerdict.PASS,
                    blocked=False,
                    needs_human_review=True,
                    checks=checks,
                    evidence={
                        **dict(report.evidence),
                        "audio_stream_missing": True,
                        "needs_human_review": True,
                    },
                )
        except Exception as exc:
            report = _unsure_report(
                ReviewGate.Q1A,
                name="audio_probe_error",
                message=f"Q1a audio check unavailable: {type(exc).__name__}: {exc}",
                evidence={
                    "path": str(target),
                    "technical_only": True,
                    "listening_pronunciation_auto_reject": False,
                },
            )
    report.evidence = {
        **dict(report.evidence),
        "render_id": render_id,
        "render_version": version,
        "automation": "render_succeeded",
    }
    return _record_auto_gate(
        database,
        subject_id=render_id,
        version=version,
        gate=ReviewGate.Q1A,
        report=report,
        reviewer="auto:q1a",
    )


def _supersede_stale_render_reviews(db, info: Mapping[str, Any]) -> list[str]:
    shot_id = info.get("shot_id")
    render_id = info.get("id")
    if not shot_id or not render_id:
        return []
    stale_ids: list[str] = []
    if _table_exists(db, "gen_render"):
        rows = db.execute(
            """SELECT id FROM gen_render
               WHERE shot_id = ? AND type = ? AND id <> ? AND stale = 1""",
            (shot_id, info.get("type") or "video", render_id),
        ).fetchall()
        stale_ids.extend(row["id"] for row in rows)
    rows = db.execute(
        "SELECT id FROM render WHERE shot_id = ? AND id <> ? AND status = 'stale'",
        (shot_id, render_id),
    ).fetchall()
    for row in rows:
        if row["id"] not in stale_ids:
            stale_ids.append(row["id"])
    if not stale_ids:
        return []
    placeholders = ",".join("?" for _ in stale_ids)
    pending = db.execute(
        f"""SELECT id FROM review
            WHERE subject_type = 'render' AND status = 'pending'
              AND subject_id IN ({placeholders})""",
        tuple(stale_ids),
    ).fetchall()
    superseded = [row["id"] for row in pending]
    if superseded:
        db.execute(
            f"""UPDATE review SET status = 'superseded', updated_at = CURRENT_TIMESTAMP
                WHERE subject_type = 'render' AND status = 'pending'
                  AND subject_id IN ({placeholders})""",
            tuple(stale_ids),
        )
    return superseded


def _q2_evidence(
    info: Mapping[str, Any], shadow_status: str
) -> dict[str, Any]:
    return {
        "source": "automation",
        "render_id": info["id"],
        "render_version": int(info["version"]),
        "render_type": info.get("type"),
        "contact_sheet_hint": "frames:" + str(info.get("frames") or 294),
        "vlm_shadow": {"status": shadow_status, "shadow_only": True},
    }


def _open_q2_pending(
    database,
    info: Mapping[str, Any],
    *,
    shadow_status: str,
) -> dict[str, Any]:
    render_id = info["id"]
    version = int(info["version"])
    with database.write() as db:
        existing = _existing_review(
            db,
            subject_type="render",
            subject_id=render_id,
            gate="Q2",
            version=version,
        )
        if existing is not None:
            record = repository.row_to_record(existing)
            return {
                "gate": "Q2",
                "review_id": record.id,
                "status": record.status.value,
                "created": False,
                "existing": True,
                "verdict": record.verdict.value if record.verdict else None,
            }
        record = repository.open_review(
            db,
            SubjectType.RENDER,
            render_id,
            ReviewGate.Q2,
            expected_version=version,
            evidence=_q2_evidence(info, shadow_status),
            notes="Opened automatically after render succeeded; human review required.",
            tags=["auto"],
            agent_name=AUTOMATION_AGENT,
        )
    return {
        "gate": "Q2",
        "review_id": record.id,
        "status": record.status.value,
        "created": True,
        "existing": False,
        "verdict": None,
    }


def _update_q2_evidence(
    db, review_id: str, shadow_doc: Mapping[str, Any]
) -> None:
    row = db.execute("SELECT evidence_json FROM review WHERE id = ?", (review_id,)).fetchone()
    if row is None:
        return
    evidence = _loads(row["evidence_json"], {}) or {}
    if not isinstance(evidence, dict):
        evidence = {}
    evidence["vlm_shadow"] = dict(shadow_doc)
    db.execute(
        "UPDATE review SET evidence_json = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (json.dumps(evidence), review_id),
    )


def _attach_shadow(
    database,
    info: Mapping[str, Any],
    q2_review_id: str,
    *,
    vlm_runner: Any,
    shadow_checklist: Sequence[str] | None,
    shadow_context: Mapping[str, Any] | None,
    shadow_profile: str | None = None,
) -> dict[str, Any]:
    render_id = info["id"]
    version = int(info["version"])
    context = dict(shadow_context or {})
    profile = shot_qa_template.normalize_qa_profile(
        shadow_profile if shadow_profile is not None else context.get("qa_profile")
    )
    if profile:
        context["qa_profile"] = profile
    if shadow_checklist:
        checklist = list(shadow_checklist)
    elif profile == shot_qa_template.SHOT_QA_PROFILE:
        checklist = list(shot_qa_template.SHOT_QA_CHECKLIST)
    else:
        checklist = list(DEFAULT_Q2_CHECKLIST)
    request = vlm.VlmReviewRequest(
        checklist=checklist,
        qa_profile=profile,
        context={
            **context,
            "render_id": render_id,
            "render_version": version,
            "series_id": info.get("series_id"),
            "render_path": info.get("path"),
            "source": "automation",
        },
    )
    principal = SimpleNamespace(agent=AUTOMATION_AGENT)
    try:
        with database.connect() as db:
            ctx = repository.resolve_subject(db, SubjectType.RENDER, render_id)
        result = vlm.invoke_shadow_runner(
            render_id, ctx, request, vlm_runner, principal, None
        )
        shadow_doc = {
            "status": "recorded",
            "review_id": result.review_id,
            "shadow": True,
            "suggested_verdict": (
                result.suggested_verdict.value if result.suggested_verdict else None
            ),
            "confidence": result.confidence,
            "provider": result.provider,
            "model": result.model,
            "model_snapshot": result.model_snapshot,
            "request_id": result.request_id,
        }
        with database.write() as db:
            vlm.store_shadow_result(
                db, ctx, render_id, result, request, principal, None
            )
            _update_q2_evidence(db, q2_review_id, shadow_doc)
        return shadow_doc
    except Error as exc:
        shadow_doc = {
            "status": "unavailable",
            "shadow": True,
            "code": exc.code,
            "message": str(exc.message or exc.code)[:300],
        }
    except Exception as exc:
        shadow_doc = {
            "status": "error",
            "shadow": True,
            "code": "vlm_failed",
            "message": type(exc).__name__,
        }
    try:
        with database.write() as db:
            _update_q2_evidence(db, q2_review_id, shadow_doc)
    except Exception:
        pass
    return shadow_doc


def create_render_reviews(
    database,
    render_id: str,
    *,
    video_probe: VideoProbe | None = None,
    audio_probe: AudioProbe | None = None,
    vlm_runner: VlmProviderRunner | Any | None = None,
    run_vlm_shadow: bool = True,
    data_root: str | os.PathLike[str] | None = None,
    video_config: Q1Config | None = None,
    shadow_checklist: Sequence[str] | None = None,
    shadow_context: Mapping[str, Any] | None = None,
    shadow_profile: str | None = None,
    ensure_q0: bool = True,
) -> dict[str, Any]:
    """Create/reuse Q1, Q1a, Q2 review rows (and optional VLM shadow)."""

    migrations.ensure_schema(database)
    if shadow_profile is None:
        shadow_profile = shot_qa_template.normalize_qa_profile(
            os.getenv("TELA_REVIEWS_VLM_PROFILE")
        )
    with database.connect() as db:
        info = _render_info(db, render_id)
        if info is None:
            raise Error("not_found", 404, subject_type="render", subject_id=render_id)
        superseded = []
        try:
            with database.write() as write_db:
                superseded = _supersede_stale_render_reviews(write_db, info)
        except Exception:
            superseded = []

    summary: dict[str, Any] = {
        "render_id": render_id,
        "render_version": int(info["version"]),
        "series_id": info.get("series_id"),
        "status": "ok",
        "superseded_review_ids": superseded,
        "q0": None,
        "q1": None,
        "q1a": None,
        "q2": None,
        "vlm_shadow": {"status": "not_run", "shadow": True},
    }

    if ensure_q0 and info.get("prompt_id"):
        try:
            summary["q0"] = ensure_q0_review(database, info["prompt_id"])
        except Exception as exc:
            summary["q0"] = {
                "status": "error",
                "created": False,
                "error": type(exc).__name__,
            }

    try:
        summary["q1"] = _run_q1(
            database,
            info,
            video_probe=video_probe,
            data_root=data_root,
            video_config=video_config,
        )
    except Exception as exc:
        logger.warning("Q1 automation failed for %s: %s", render_id, exc)
        summary["q1"] = {"status": "error", "created": False, "error": type(exc).__name__}

    try:
        summary["q1a"] = _run_q1a(database, info, audio_probe=audio_probe)
    except Exception as exc:
        logger.warning("Q1a automation failed for %s: %s", render_id, exc)
        summary["q1a"] = {"status": "error", "created": False, "error": type(exc).__name__}

    shadow_wanted = run_vlm_shadow and vlm_runner is not None
    if shadow_wanted:
        configured = getattr(vlm_runner, "is_configured", None)
        if callable(configured):
            try:
                shadow_wanted = bool(configured())
            except Exception:
                shadow_wanted = False
    shadow_status = "pending" if shadow_wanted else "not_run"
    try:
        q2 = _open_q2_pending(database, info, shadow_status=shadow_status)
        summary["q2"] = q2
    except Exception as exc:
        logger.warning("Q2 pending automation failed for %s: %s", render_id, exc)
        summary["q2"] = {"status": "error", "created": False, "error": type(exc).__name__}
        q2 = None

    if q2 is not None and q2.get("review_id") and shadow_wanted:
        shadow_doc = _attach_shadow(
            database,
            info,
            q2["review_id"],
            vlm_runner=vlm_runner,
            shadow_checklist=shadow_checklist,
            shadow_context=shadow_context,
            shadow_profile=shadow_profile,
        )
        summary["vlm_shadow"] = shadow_doc
        if isinstance(summary.get("q2"), dict):
            summary["q2"]["vlm_shadow"] = shadow_doc
    elif q2 is not None and isinstance(summary.get("q2"), dict):
        summary["q2"]["vlm_shadow"] = {"status": "not_run", "shadow": True}
    return summary


# ---------------------------------------------------------------------------
# Generation completion hook
# ---------------------------------------------------------------------------


def automation_enabled(app_state: Any) -> bool:
    if app_state is not None:
        explicit = getattr(app_state, "reviews_automation_enabled", None)
        if explicit is not None:
            return bool(explicit)
    return _env_flag("TELA_REVIEWS_AUTOMATION", True)


def _auto_vlm_shadow_enabled(app_state: Any, runner: Any) -> bool:
    if runner is None:
        return False
    explicit = None
    if app_state is not None:
        explicit = getattr(app_state, "reviews_auto_vlm_shadow", None)
        if explicit is None:
            explicit = getattr(app_state, "reviews_vlm_shadow_auto", None)
    if explicit is not None:
        if bool(explicit):
            return True
    elif _env_flag("TELA_REVIEWS_AUTO_VLM_SHADOW", False):
        return True
    # Explicitly injected fake/test runners are treated as opted-in; the
    # default lazy runner only runs shadow when the flag above is enabled.
    if isinstance(runner, LazyVlmRunner):
        return False
    return True


def on_render_succeeded(runtime: Any, render_id: str, job: Any = None) -> dict[str, Any] | None:
    """Safe post-success hook invoked by the generation runtime.

    Never raises: failures are logged and recorded as a
    ``review.automation_failed`` event so the render job remains succeeded.
    """

    app_state = getattr(runtime, "app_state", None)
    if not render_id or not automation_enabled(app_state):
        return None
    runner = getattr(app_state, "vlm_runner", None) if app_state is not None else None
    run_shadow = _auto_vlm_shadow_enabled(app_state, runner)
    video_probe = (
        getattr(
            app_state,
            "reviews_video_probe",
            getattr(app_state, "video_probe", None),
        )
        if app_state
        else None
    )
    audio_probe = (
        getattr(
            app_state,
            "reviews_audio_probe",
            getattr(app_state, "audio_probe", None),
        )
        if app_state
        else None
    )
    settings = getattr(runtime, "settings", None)
    data_root = getattr(settings, "data_root", None)
    database = getattr(runtime, "db", None)
    profile = None
    if app_state is not None:
        profile = shot_qa_template.normalize_qa_profile(
            getattr(app_state, "reviews_vlm_profile", None)
        )
    if profile is None:
        profile = shot_qa_template.normalize_qa_profile(
            os.getenv("TELA_REVIEWS_VLM_PROFILE")
        )
    try:
        return create_render_reviews(
            database,
            render_id,
            video_probe=video_probe,
            audio_probe=audio_probe,
            vlm_runner=runner if run_shadow else None,
            run_vlm_shadow=run_shadow,
            shadow_profile=profile,
            data_root=data_root,
        )
    except Exception as exc:
        logger.warning("review automation failed for render %s: %s", render_id, exc)
        try:
            series_id = None
            with database.connect() as db:
                info = _render_info(db, render_id)
                series_id = info.get("series_id") if info else None
            with database.write() as db:
                events.append(
                    db,
                    "review.automation_failed",
                    render_id,
                    {
                        "render_id": render_id,
                        "job_id": getattr(job, "id", None),
                        "error": type(exc).__name__,
                        "message": str(exc)[:300],
                    },
                    series_id,
                )
        except Exception:
            pass
        return {
            "render_id": render_id,
            "status": "error",
            "error": type(exc).__name__,
        }


__all__ = [
    "AUTOMATION_AGENT",
    "FfmpegVideoProbe",
    "FfprobeVideoProbe",
    "automation_enabled",
    "create_render_reviews",
    "ensure_q0_review",
    "on_render_succeeded",
]
