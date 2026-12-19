"""Q1a audio technical checks (plan v4.7).

Wraps ``app.audio.qa.check_audio_q1a``: duration <= 12.25 s, integrated
loudness near -16 LUFS, true peak <= -1 dBTP, silence segments and
clipping/pops. Q1a is non-blocking and never judges pronunciation or how a
voice sounds (those are human/Whisper Q2 items); unmeasurable items are
``unsure`` and technical failures never auto-reject a take.
"""

from __future__ import annotations

from typing import Any

from ..audio.qa import AudioProbe, AudioQAError, AudioQ1aReport, check_audio_q1a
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


def evaluate_q1a(
    path: str,
    *,
    probe: AudioProbe | None = None,
    expected_max_duration: float = 12.25,
    target_lufs: float = -16.0,
    lufs_tolerance: float = 1.5,
    max_true_peak_db: float = -1.0,
    max_silence_segment_sec: float | None = 2.0,
    max_silence_total_sec: float | None = 3.0,
    clipping_threshold_samples: int = 0,
    min_duration_sec: float = 0.01,
    duration_tolerance_sec: float = 1e-3,
) -> GateCheckReport:
    """Run Q1a checks and convert the audio report into per-item checks."""

    try:
        audio_report: AudioQ1aReport = check_audio_q1a(
            path,
            expected_max_duration,
            probe=probe,
            target_lufs=target_lufs,
            lufs_tolerance=lufs_tolerance,
            max_true_peak_db=max_true_peak_db,
            max_silence_segment_sec=max_silence_segment_sec,
            max_silence_total_sec=max_silence_total_sec,
            clipping_threshold_samples=clipping_threshold_samples,
            min_duration_sec=min_duration_sec,
            duration_tolerance_sec=duration_tolerance_sec,
        )
    except AudioQAError as exc:
        raise Error("invalid_input", 422, field="q1a", message=str(exc)) from exc

    checks = [
        CheckItem(
            name=result.name,
            status=CheckStatus(result.status.value),
            measured=result.measured,
            threshold=result.threshold,
            message=result.message,
        )
        for result in audio_report.results
    ]
    verdict = verdict_from_checks(checks)
    evidence: dict[str, Any] = {
        "path": audio_report.path,
        "audio_report": audio_report.to_dict(),
        "technical_only": True,
        "listening_pronunciation_auto_reject": False,
    }
    return GateCheckReport(
        gate=ReviewGate.Q1A,
        verdict=verdict,
        passed=verdict is ReviewVerdict.PASS,
        blocked=False,
        needs_human_review=audio_report.needs_human_review,
        checks=checks,
        evidence=evidence,
    )


def run_q1a_check(
    database,
    subject_type: SubjectType | str,
    subject_id: str,
    path: str | None = None,
    *,
    probe: AudioProbe | None = None,
    record: bool = True,
    **audio_kwargs: Any,
) -> GateCheckReport:
    """Run Q1a for a render/cut subject and record a Q1a review row.

    ``probe`` is injected (fake in tests; ``FfmpegAudioProbe`` in production).
    The recorded review is non-blocking; non-pass items mark
    ``needs_human_review`` in evidence instead of auto-rejecting the take.
    """

    migrations.ensure_schema(database)
    if record:
        context = database.write()
    else:
        context = database.connect()
    with context as db:
        ctx = repository.resolve_subject(db, subject_type, subject_id)
        target_path = path or ctx.path
        if not target_path:
            raise Error("invalid_input", 422, field="path", message="no audio path to probe")
        report = evaluate_q1a(target_path, probe=probe, **audio_kwargs)
        report.subject_type = ctx.subject_type
        report.subject_id = ctx.subject_id
        report.expected_version = ctx.expected_version
        report.evidence = dict(report.evidence)
        report.evidence["blocked"] = False
        if record:
            stored = repository.record_auto_review(
                db,
                subject_type=ctx.subject_type,
                subject_id=ctx.subject_id,
                expected_version=ctx.expected_version,
                gate=ReviewGate.Q1A,
                checks=report.checks,
                verdict=report.verdict,
                evidence=report.evidence,
                needs_human_review=report.needs_human_review,
                blocked=False,
                reviewer="auto:q1a",
            )
            report.review_id = stored.id
        return report
