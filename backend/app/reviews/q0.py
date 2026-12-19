"""Q0 prompt gate (plan v4.7).

Q0 is the only gate that blocks rendering: a prompt must come from a valid
``h3-prompt-writing`` provenance credential (source, skill_version, nonce and
signature challenge), pass structural validation (timeline reaching 12.25 s
for the standard 294 frames @ 24 fps shot) and have voice consent when the
series uses ``external_dub``. Invalid prompts are rejected and recorded as a
failed Q0 review; they must not enter rendering.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ..core.errors import Error
from . import migrations, repository
from .models import (
    CheckItem,
    CheckStatus,
    GateCheckReport,
    ReviewGate,
    ReviewVerdict,
    SubjectType,
    verdict_from_checks,
)

DEFAULT_REQUIRED_FIELDS: tuple[str, ...] = (
    "integrated_multimodal_description",
    "overall_soundscape",
    "non_diegetic_music",
)
DEFAULT_END_SECONDS = 12.25

_SECONDS_RE = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)\s*(?:s\b|sec(?:onds?)?\b|秒)", re.IGNORECASE
)
_CLOCK_RE = re.compile(r"(?<![\d:])(\d{1,2}):(\d{2}(?:\.\d+)?)")


def _get(row: Mapping[str, Any], key: str, default: Any = None) -> Any:
    try:
        value = row[key]
    except (KeyError, IndexError):
        return default
    return default if value is None else value


def validate_prompt_structure(
    prompt: str | None,
    *,
    required_fields: Sequence[str] = DEFAULT_REQUIRED_FIELDS,
    end_seconds: float = DEFAULT_END_SECONDS,
    tolerance: float = 0.01,
) -> list[str]:
    """Validate minimal H3 prompt structure and the 12.25 s timeline end.

    Returns a list of human-readable errors (empty when valid). The check is
    intentionally simple/self-contained: required prompt fields must appear
    and time markers (``12.25s``, ``12.25 sec`` or ``mm:ss``) must end at the
    configured timeline length.
    """

    text = prompt or ""
    errors: list[str] = []
    if not text.strip():
        errors.append("prompt is empty")
        return errors

    lowered = text.casefold()
    for field in required_fields:
        if field.casefold() not in lowered:
            errors.append(f"missing required field: {field}")

    ends: list[float] = []
    for match in _SECONDS_RE.finditer(text):
        try:
            ends.append(float(match.group(1)))
        except ValueError:
            continue
    for match in _CLOCK_RE.finditer(text):
        try:
            ends.append(int(match.group(1)) * 60 + float(match.group(2)))
        except ValueError:
            continue

    if not ends:
        errors.append(f"timeline end not found; timeline must end at {end_seconds:g}s")
    else:
        latest = max(ends)
        if latest > end_seconds + tolerance:
            errors.append(f"timeline exceeds {end_seconds:g}s (found {latest:g}s)")
        elif abs(latest - end_seconds) > tolerance:
            errors.append(
                f"timeline must end at {end_seconds:g}s (found {latest:g}s)"
            )
    return errors


def _check(
    name: str,
    passed: bool,
    *,
    measured: Any = None,
    threshold: Any = None,
    message: str,
) -> CheckItem:
    return CheckItem(
        name=name,
        status=CheckStatus.PASS if passed else CheckStatus.FAIL,
        measured=measured,
        threshold=threshold,
        message=message,
    )


def check_q0_prompt(
    row: Mapping[str, Any],
    *,
    series_audio_policy: str = "native",
    voice_consent_ok: bool | None = None,
    prompt_text: str | None = None,
    required_fields: Sequence[str] = DEFAULT_REQUIRED_FIELDS,
    end_seconds: float = DEFAULT_END_SECONDS,
    structure_validator: Callable[[str], list[str]] | None = None,
    verify_nonce: str | None = None,
    verify_signature: str | None = None,
) -> list[CheckItem]:
    """Evaluate Q0 checks for one ``prompt_task`` row (pure, no DB)."""

    checks: list[CheckItem] = []

    status_value = _get(row, "status", None)
    checks.append(
        _check(
            "prompt_status",
            status_value == "submitted",
            measured=status_value,
            threshold="submitted",
            message=(
                "prompt was submitted"
                if status_value == "submitted"
                else f"prompt status is {status_value!r}, expected 'submitted'"
            ),
        )
    )

    source = _get(row, "source", None)
    checks.append(
        _check(
            "source",
            source == "h3-prompt-writing",
            measured=source,
            threshold="h3-prompt-writing",
            message=(
                "source credential is h3-prompt-writing"
                if source == "h3-prompt-writing"
                else f"invalid prompt source: {source!r}"
            ),
        )
    )

    skill_version = _get(row, "skill_version", None)
    skill_ok = isinstance(skill_version, str) and bool(skill_version.strip())
    checks.append(
        _check(
            "skill_version",
            skill_ok,
            measured=skill_version,
            threshold="non-empty",
            message=(
                f"skill_version {skill_version}"
                if skill_ok
                else "skill_version is missing"
            ),
        )
    )

    nonce = _get(row, "nonce", None)
    signature = _get(row, "signature", None)
    nonce_ok = isinstance(nonce, str) and bool(nonce)
    signature_ok = isinstance(signature, str) and bool(signature)
    if nonce_ok and verify_nonce is not None:
        nonce_ok = secrets.compare_digest(nonce, verify_nonce)
    if signature_ok and verify_signature is not None:
        signature_ok = secrets.compare_digest(signature, verify_signature)
    provenance_ok = nonce_ok and signature_ok
    checks.append(
        _check(
            "nonce_signature",
            provenance_ok,
            measured={"nonce_present": bool(nonce), "signature_present": bool(signature)},
            threshold="nonce and signature required",
            message=(
                "nonce and signature challenge verified"
                if provenance_ok
                else "missing or mismatched nonce/signature credential"
            ),
        )
    )

    prompt = prompt_text if prompt_text is not None else _get(row, "prompt", None)
    prompt_ok = isinstance(prompt, str) and bool(prompt.strip())
    checks.append(
        _check(
            "prompt_present",
            prompt_ok,
            measured=bool(prompt_ok),
            threshold=True,
            message="prompt text present" if prompt_ok else "prompt text is empty",
        )
    )

    if structure_validator is not None:
        structure_errors = structure_validator(prompt or "")
    else:
        structure_errors = validate_prompt_structure(
            prompt or "",
            required_fields=required_fields,
            end_seconds=end_seconds,
        )
    checks.append(
        _check(
            "structure",
            not structure_errors,
            measured=list(structure_errors),
            threshold=["0 structure errors", f"timeline ends at {end_seconds:g}s"],
            message=(
                "structure validation passed"
                if not structure_errors
                else "; ".join(structure_errors)
            ),
        )
    )

    if series_audio_policy == "external_dub":
        consent_ok = voice_consent_ok is True
        checks.append(
            _check(
                "voice_consent",
                consent_ok,
                measured=voice_consent_ok,
                threshold="voice card consent/license required for external_dub",
                message=(
                    "voice consent verified"
                    if consent_ok
                    else "external_dub requires recorded voice consent/license"
                ),
            )
        )
    else:
        checks.append(
            _check(
                "voice_consent",
                True,
                measured=voice_consent_ok,
                threshold="required only for external_dub",
                message=f"voice consent not required for audio_policy={series_audio_policy}",
            )
        )
    return checks


def _evaluate(
    db,
    prompt_id: str,
    *,
    record: bool,
    prompt_text: str | None,
    series_audio_policy: str | None,
    voice_consent_ok: bool | None,
    required_fields: Sequence[str],
    end_seconds: float,
    structure_validator: Callable[[str], list[str]] | None,
    verify_nonce: str | None,
    verify_signature: str | None,
) -> GateCheckReport:
    row = db.execute(
        """SELECT p.*,
                  ep.series_id AS series_id,
                  COALESCE(se.audio_policy, 'native') AS series_audio_policy
           FROM prompt_task p
           LEFT JOIN shot s ON s.id = p.shot_id
           LEFT JOIN episode ep ON ep.id = s.episode_id
           LEFT JOIN series se ON se.id = ep.series_id
           WHERE p.id = ?""",
        (prompt_id,),
    ).fetchone()
    if not row:
        raise Error("not_found", 404, subject_type="prompt", subject_id=prompt_id)

    policy = series_audio_policy or _get(row, "series_audio_policy", "native")
    checks = check_q0_prompt(
        row,
        series_audio_policy=policy,
        voice_consent_ok=voice_consent_ok,
        prompt_text=prompt_text,
        required_fields=required_fields,
        end_seconds=end_seconds,
        structure_validator=structure_validator,
        verify_nonce=verify_nonce,
        verify_signature=verify_signature,
    )
    verdict = verdict_from_checks(checks)
    passed = verdict is ReviewVerdict.PASS
    blocked = not passed  # Q0 blocks rendering when not passed.

    evidence: dict[str, Any] = {
        "prompt_id": prompt_id,
        "series_audio_policy": policy,
        "blocked": blocked,
        "prompt_status": _get(row, "status", None),
        "source": _get(row, "source", None),
        "skill_version": _get(row, "skill_version", None),
        "author_agent": _get(row, "author_agent", None),
        "author_model": _get(row, "model", None),
        "expected_version": int(_get(row, "expected_version", 1)),
    }
    review_id: str | None = None
    final_verdict = verdict
    final_checks = checks
    final_evidence = evidence
    final_blocked = blocked
    if record:
        existing = db.execute(
            """SELECT * FROM review
               WHERE subject_type = 'prompt' AND subject_id = ? AND gate = 'Q0'
                 AND expected_version = ? AND status <> 'shadow'
               ORDER BY rowid DESC LIMIT 1""",
            (prompt_id, int(_get(row, "expected_version", 1))),
        ).fetchone()
        if existing is not None:
            # Idempotent per prompt version: reuse the recorded Q0 row and
            # report its stored verdict/checks so callers see the same result.
            review_id = existing["id"]
            try:
                stored_evidence = json.loads(existing["evidence_json"] or "{}")
            except (TypeError, ValueError):
                stored_evidence = {}
            stored_verdict = _get(existing, "verdict", None)
            if stored_verdict:
                final_verdict = ReviewVerdict(stored_verdict)
            stored_checks = []
            for raw in stored_evidence.get("checks") or []:
                try:
                    stored_checks.append(CheckItem.model_validate(raw))
                except Exception:
                    stored_checks = []
                    break
            if stored_checks:
                final_checks = stored_checks
            if stored_evidence:
                final_evidence = stored_evidence
            final_blocked = bool(
                stored_evidence.get("blocked", final_verdict is not ReviewVerdict.PASS)
            )
        else:
            record_obj = repository.record_auto_review(
                db,
                subject_type=SubjectType.PROMPT,
                subject_id=prompt_id,
                expected_version=int(_get(row, "expected_version", 1)),
                gate=ReviewGate.Q0,
                checks=checks,
                verdict=verdict,
                evidence=evidence,
                needs_human_review=False,
                blocked=blocked,
                reviewer="auto:q0",
            )
            review_id = record_obj.id

    final_passed = final_verdict is ReviewVerdict.PASS
    return GateCheckReport(
        gate=ReviewGate.Q0,
        verdict=final_verdict,
        passed=final_passed,
        blocked=final_blocked,
        needs_human_review=False,
        checks=final_checks,
        evidence=final_evidence,
        review_id=review_id,
        subject_type=SubjectType.PROMPT,
        subject_id=prompt_id,
        expected_version=int(_get(row, "expected_version", 1)),
    )


def run_q0_gate(
    database,
    prompt_id: str,
    *,
    record: bool = True,
    prompt_text: str | None = None,
    series_audio_policy: str | None = None,
    voice_consent_ok: bool | None = None,
    required_fields: Sequence[str] = DEFAULT_REQUIRED_FIELDS,
    end_seconds: float = DEFAULT_END_SECONDS,
    structure_validator: Callable[[str], list[str]] | None = None,
    verify_nonce: str | None = None,
    verify_signature: str | None = None,
) -> GateCheckReport:
    """Run the Q0 prompt gate and optionally record a Q0 review row."""

    kwargs = {
        "prompt_text": prompt_text,
        "series_audio_policy": series_audio_policy,
        "voice_consent_ok": voice_consent_ok,
        "required_fields": required_fields,
        "end_seconds": end_seconds,
        "structure_validator": structure_validator,
        "verify_nonce": verify_nonce,
        "verify_signature": verify_signature,
    }
    migrations.ensure_schema(database)
    if record:
        with database.write() as db:
            return _evaluate(db, prompt_id, record=True, **kwargs)
    with database.connect() as db:
        return _evaluate(db, prompt_id, record=False, **kwargs)
