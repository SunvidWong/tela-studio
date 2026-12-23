"""Report builders: summary, JSON report, terminal text and self-contained HTML."""

from __future__ import annotations

import html
import json
import math
from pathlib import Path
from typing import Any

from . import config
from .config_diagnosis import DIAGNOSIS_SCHEMA, diagnose_config
from .models import CheckResult, QAStatus
from .retry import outcome_signature

_STATUS_LABELS = {
    QAStatus.PASS.value: "PASS",
    QAStatus.FAIL.value: "FAIL",
    QAStatus.WARN.value: "WARN",
    QAStatus.SKIP.value: "SKIP",
}
_SEVERITY_ORDER = {QAStatus.FAIL.value: 0, QAStatus.WARN.value: 1, QAStatus.SKIP.value: 2, QAStatus.PASS.value: 3}


def json_safe(value: Any) -> Any:
    """Recursively convert values to strict JSON-compatible primitives."""

    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if isinstance(value, QAStatus):
        return value.value
    return str(value)


def summarize_checks(checks: list[CheckResult]) -> dict[str, Any]:
    counts = dict.fromkeys((QAStatus.PASS.value, QAStatus.FAIL.value, QAStatus.WARN.value, QAStatus.SKIP.value), 0)
    layer_counts: dict[str, dict[str, Any]] = {}
    for check in checks:
        status = check.status.value
        counts[status] = counts.get(status, 0) + 1
        layer = layer_counts.setdefault(
            check.layer,
            {
                "counts": {
                    QAStatus.PASS.value: 0,
                    QAStatus.FAIL.value: 0,
                    QAStatus.WARN.value: 0,
                    QAStatus.SKIP.value: 0,
                },
                "hard_failures": 0,
            },
        )
        layer["counts"][status] += 1
        if check.status is QAStatus.FAIL and check.hard_fail:
            layer["hard_failures"] += 1
    hard_failures = sum(1 for check in checks if check.status is QAStatus.FAIL and check.hard_fail)
    if hard_failures:
        status = QAStatus.FAIL.value
    elif counts[QAStatus.WARN.value]:
        status = QAStatus.WARN.value
    else:
        status = QAStatus.PASS.value
    score = max(
        config.SCORE_MIN,
        100 - config.SCORE_FAIL_PENALTY * counts[QAStatus.FAIL.value] - config.SCORE_WARN_PENALTY * counts[QAStatus.WARN.value],
    )
    layers: dict[str, dict[str, Any]] = {}
    for layer in (config.LAYER_TECHNICAL, config.LAYER_STRUCTURE, config.LAYER_REVIEW, config.LAYER_BASELINE):
        data = layer_counts.get(layer)
        if not data:
            layers[layer] = {
                "title": config.LAYER_TITLES[layer],
                "status": QAStatus.SKIP.value,
                "score": None,
                "counts": dict.fromkeys(
                    (QAStatus.PASS.value, QAStatus.FAIL.value, QAStatus.WARN.value, QAStatus.SKIP.value), 0
                ),
                "hard_failures": 0,
            }
            continue
        layer_counts_value = data["counts"]
        layer_hard = data["hard_failures"]
        if layer_hard:
            layer_status = QAStatus.FAIL.value
        elif layer_counts_value[QAStatus.WARN.value]:
            layer_status = QAStatus.WARN.value
        elif layer_counts_value[QAStatus.FAIL.value]:
            layer_status = QAStatus.FAIL.value
        elif layer_counts_value[QAStatus.PASS.value] or layer_counts_value[QAStatus.SKIP.value]:
            layer_status = QAStatus.PASS.value if layer_counts_value[QAStatus.PASS.value] else QAStatus.SKIP.value
        else:
            layer_status = QAStatus.SKIP.value
        total_checks = sum(layer_counts_value.values())
        layer_score = (
            max(
                config.SCORE_MIN,
                100
                - config.SCORE_FAIL_PENALTY * layer_counts_value[QAStatus.FAIL.value]
                - config.SCORE_WARN_PENALTY * layer_counts_value[QAStatus.WARN.value],
            )
            if total_checks
            else None
        )
        layers[layer] = {
            "title": config.LAYER_TITLES[layer],
            "status": layer_status,
            "score": layer_score,
            "counts": layer_counts_value,
            "hard_failures": layer_hard,
        }
    return {
        "status": status,
        "score": score,
        "hard_failure_count": hard_failures,
        "failure_count": counts[QAStatus.FAIL.value],
        "warning_count": counts[QAStatus.WARN.value],
        "skip_count": counts[QAStatus.SKIP.value],
        "pass_count": counts[QAStatus.PASS.value],
        "counts": counts,
        "layers": layers,
    }


def _event_issues(events: dict[str, Any]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    cuts = events.get("cuts") or {}
    for row in cuts.get("rows") or []:
        if row.get("status") in (QAStatus.FAIL.value, QAStatus.WARN.value):
            issues.append(
                {
                    "layer": config.LAYER_STRUCTURE,
                    "check_id": "scene_cuts",
                    "severity": row["status"],
                    "message": f"cut {row.get('id')}: {row.get('message')}",
                    "timecode": row.get("expected_timecode") or row.get("detected_timecode"),
                    "start_sec": row.get("expected_sec") or row.get("detected_sec"),
                    "end_sec": row.get("expected_sec") or row.get("detected_sec"),
                }
            )
    subtitles = events.get("subtitles") or {}
    for row in subtitles.get("rows") or []:
        if row.get("status") in (QAStatus.FAIL.value, QAStatus.WARN.value):
            issues.append(
                {
                    "layer": config.LAYER_STRUCTURE,
                    "check_id": "subtitle_timing",
                    "severity": row["status"],
                    "message": f"subtitle {row.get('id')}: {row.get('message')}",
                    "timecode": row.get("expected_timecode") or row.get("actual_timecode"),
                    "start_sec": row.get("expected_start_sec") or row.get("actual_start_sec"),
                    "end_sec": row.get("expected_end_sec") or row.get("actual_end_sec"),
                }
            )
    for key, check_id, label in (
        ("audio_events", "audio_events", "audio event"),
        ("audio_sync", "audio_sync", "audio sync"),
        ("asr", "asr_alignment", "dialogue"),
    ):
        section = events.get(key) or {}
        for row in section.get("rows") or []:
            if row.get("status") in (QAStatus.FAIL.value, QAStatus.WARN.value):
                issues.append(
                    {
                        "layer": config.LAYER_STRUCTURE,
                        "check_id": check_id,
                        "severity": row["status"],
                        "message": f"{label} {row.get('id')}: {row.get('message')}",
                        "timecode": row.get("expected_timecode") or row.get("expected_timecode"),
                        "start_sec": row.get("expected_start_sec"),
                        "end_sec": row.get("expected_end_sec"),
                    }
                )
    return issues


def collect_issues(checks: list[CheckResult], events: dict[str, Any], baseline_info: dict[str, Any] | None) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for check in checks:
        if check.status not in (QAStatus.FAIL, QAStatus.WARN):
            continue
        issues.append(
            {
                "layer": check.layer,
                "check_id": check.id,
                "severity": check.status.value,
                "message": check.message or check.name,
                "timecode": check.timecode,
                "start_sec": check.start_sec,
                "end_sec": check.end_sec,
            }
        )
    issues.extend(_event_issues(events))
    if baseline_info:
        for regression in baseline_info.get("regressions") or []:
            if regression.get("metric") != "segment_metrics":
                continue
            issues.append(
                {
                    "layer": config.LAYER_BASELINE,
                    "check_id": "baseline_segments",
                    "severity": regression.get("status") or QAStatus.FAIL.value,
                    "message": f"segment {regression.get('segment_index')}: {regression.get('message')}",
                    "timecode": f"{regression.get('start_sec')}s - {regression.get('end_sec')}s",
                    "start_sec": regression.get("start_sec"),
                    "end_sec": regression.get("end_sec"),
                }
            )
    seen: set[tuple[Any, ...]] = set()
    unique: list[dict[str, Any]] = []
    for issue in issues:
        key = (issue.get("layer"), issue.get("check_id"), issue.get("timecode"), issue.get("message"))
        if key in seen:
            continue
        seen.add(key)
        unique.append(issue)
    layer_order = {
        config.LAYER_TECHNICAL: 0,
        config.LAYER_STRUCTURE: 1,
        config.LAYER_REVIEW: 2,
        config.LAYER_BASELINE: 3,
    }
    unique.sort(
        key=lambda item: (
            _SEVERITY_ORDER.get(item.get("severity") or "", 9),
            layer_order.get(item.get("layer") or "", 9),
            item.get("start_sec") if item.get("start_sec") is not None else 1e12,
        )
    )
    return unique


def build_report_dict(run: Any, *, artifacts: dict[str, str] | None = None) -> dict[str, Any]:
    checks: list[CheckResult] = list(run.checks)
    summary = summarize_checks(checks)
    events = run.events or {}
    baseline_info = run.baseline or {"compared": False, "saved": None}
    vlm_info = run.vlm or {"requested": False, "status": "not_requested", "reason": None}
    thumbnails_meta = [
        {"time_sec": item.get("time_sec"), "timecode": item.get("timecode")}
        for item in (run.thumbnails or [])
    ]
    layers: dict[str, Any] = {}
    for layer in (config.LAYER_TECHNICAL, config.LAYER_STRUCTURE, config.LAYER_REVIEW, config.LAYER_BASELINE):
        layer_checks = [check.to_dict() for check in checks if check.layer == layer]
        layer_summary = summary["layers"][layer]
        layers[layer] = {
            "title": layer_summary["title"],
            "status": layer_summary["status"],
            "score": layer_summary["score"],
            "counts": layer_summary["counts"],
            "hard_failures": layer_summary["hard_failures"],
            "checks": layer_checks,
        }
    layers[config.LAYER_STRUCTURE]["events"] = events
    layers[config.LAYER_REVIEW]["vlm"] = vlm_info
    layers[config.LAYER_REVIEW]["thumbnails"] = thumbnails_meta
    layers[config.LAYER_BASELINE]["baseline"] = baseline_info
    spec = run.spec
    media = run.media
    # Manifest/export specs can point at an expected subtitle file instead of
    # inline cues; the structure pass loads those cues into events.subtitles.
    # Report the effective expected count rather than only len(spec.subtitles)
    # (which is 0 for file-backed expected subtitles).
    expected_subtitle_count = len(spec.subtitles)
    if not expected_subtitle_count:
        subtitle_events = events.get("subtitles") if isinstance(events, dict) else None
        if isinstance(subtitle_events, dict):
            loaded_expected = subtitle_events.get("expected")
            if isinstance(loaded_expected, list):
                expected_subtitle_count = len(loaded_expected)
    report: dict[str, Any] = {
        "schema_version": config.QA_SCHEMA_VERSION,
        "tool": {"name": config.TOOL_NAME, "version": config.TOOL_VERSION},
        "generated_at": run.generated_at,
        "status": summary["status"],
        "score": summary["score"],
        "hard_failure_count": summary["hard_failure_count"],
        "failure_count": summary["failure_count"],
        "warning_count": summary["warning_count"],
        "skip_count": summary["skip_count"],
        "pass_count": summary["pass_count"],
        # Stable fingerprint of the non-PASS checks.  Multi-seed runners
        # compare it across attempts to tell a random miss from a systematic
        # one instead of burning GPU time on more seeds (see app.qa.retry).
        "outcome_signature": outcome_signature({"checks": [check.to_dict() for check in checks]}),
        "video": {
            "path": run.video_path,
            "sha256": run.video_sha256,
            "size_bytes": run.video_size_bytes,
            "duration_sec": media.duration_sec if media else None,
            "media": media.to_dict() if media else None,
        },
        "expected": {
            "source_path": run.spec_info.get("source_path"),
            "source_format": run.spec_info.get("source_format"),
            "name": spec.name,
            "duration_sec": spec.resolved_duration_sec(),
            "notes": list(run.spec_info.get("notes") or []),
            "shots": len(spec.shots),
            "subtitles": expected_subtitle_count,
            "audio_events": len(spec.audio_events),
            "dialogue": len(spec.dialogue),
            "subtitles_file": spec.subtitles_file,
            "observed_subtitles_file": spec.observed_subtitles_file,
            "subtitles_mode": spec.subtitles_mode,
        },
        "thresholds": run.thresholds.model_dump(mode="json"),
        "summary": summary,
        "layers": layers,
        "checks": [check.to_dict() for check in checks],
        "events": events,
        "issues": collect_issues(checks, events, baseline_info),
        "baseline": baseline_info,
        "vlm": vlm_info,
        "thumbnails": thumbnails_meta,
        "measurements": run.measurements.to_dict() if run.measurements else None,
        "detected_cuts": run.detected_cuts,
        "limitations": list(config.QA_LIMITATIONS),
        "artifacts": artifacts or {"json": None, "html": None},
    }
    # Configuration-level diagnosis embedded in every QA report.  When the
    # caller supplied render sidecar/preset/request/attempt history through
    # ``run.config_context`` this points at concrete config problems (LoRA,
    # sampling, frames/resolution, first frame, audio, prompt lint); after two
    # consecutive failed attempts it also sets ``stop_retrying``.
    try:
        diagnosis = diagnose_config(
            qa_report=report,
            config_context=getattr(run, "config_context", None) or {},
        )
    except Exception as exc:  # diagnosis must never break report generation
        diagnosis = {
            "schema": DIAGNOSIS_SCHEMA,
            "error": f"{type(exc).__name__}: {exc}",
            "green": bool(report.get("status") == config.STATUS_PASS),
            "stop_retrying": False,
            "stop_reason": "diagnosis_error",
            "next_step": "none",
            "attempts_evaluated": 0,
            "consecutive_failures": 0,
            "warn_only": False,
            "repeat_threshold": 2,
            "attempt_statuses": [],
            "config_suspicion": [],
            "suspicion_count": 0,
            "suggested_next_steps": [],
            "summary": f"config diagnosis failed: {type(exc).__name__}: {exc}",
        }
    report["config_diagnosis"] = diagnosis
    report["config_suspicion"] = diagnosis.get("config_suspicion") or []
    report["stop_retrying"] = bool(diagnosis.get("stop_retrying"))
    return json_safe(report)


def _compact(value: Any, limit: int = 120) -> str:
    if value is None:
        return "—"
    try:
        text = json.dumps(json_safe(value), ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        text = str(value)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def render_text_summary(report: dict[str, Any]) -> str:
    lines: list[str] = []
    video = report.get("video") or {}
    lines.append(f"Tela Studio Video QA — {report.get('tool', {}).get('name')} {report.get('tool', {}).get('version')}")
    lines.append(f"Video : {video.get('path')}")
    lines.append(
        f"Status: {_STATUS_LABELS.get(report.get('status'), str(report.get('status')).upper())}  "
        f"Score: {report.get('score')}/100  "
        f"(fail {report.get('failure_count', 0)}, warn {report.get('warning_count', 0)}, "
        f"skip {report.get('skip_count', 0)}, pass {report.get('pass_count', 0)})"
    )
    expected = report.get("expected") or {}
    lines.append(
        f"Spec  : {expected.get('source_format')} {expected.get('source_path') or '(none)'}  "
        f"duration={expected.get('duration_sec')}"
    )
    signature = report.get("outcome_signature") or {}
    if isinstance(signature, dict) and not signature.get("green", True):
        tokens = signature.get("tokens") or []
        lines.append(
            f"Outcome: {signature.get('digest')}  [{', '.join(str(token) for token in tokens)}]"
        )
    for layer in (config.LAYER_TECHNICAL, config.LAYER_STRUCTURE, config.LAYER_REVIEW, config.LAYER_BASELINE):
        layer_info = (report.get("layers") or {}).get(layer) or {}
        lines.append("")
        lines.append(
            f"[{_STATUS_LABELS.get(layer_info.get('status'), 'SKIP')}] {layer_info.get('title', layer)} "
            f"(score {layer_info.get('score')})"
        )
        for check in layer_info.get("checks") or []:
            status = _STATUS_LABELS.get(check.get("status"), "?")
            timecode = f" @ {check['timecode']}" if check.get("timecode") else ""
            parts = [f"  [{status}] {check.get('id')}{timecode}: {check.get('message') or check.get('name')}"]
            if check.get("expected") is not None or check.get("actual") is not None:
                parts.append(
                    f"      expected={_compact(check.get('expected'))} actual={_compact(check.get('actual'))}"
                )
            lines.extend(parts)
    issues = report.get("issues") or []
    if issues:
        lines.append("")
        lines.append(f"Issues ({len(issues)}):")
        for issue in issues:
            tc = f" @ {issue['timecode']}" if issue.get("timecode") else ""
            lines.append(
                f"  - [{str(issue.get('severity')).upper()}] {issue.get('layer')} {issue.get('check_id')}{tc}: "
                f"{issue.get('message')}"
            )
    baseline = report.get("baseline") or {}
    if baseline.get("compared"):
        lines.append("")
        regressions = baseline.get("regressions") or []
        lines.append(f"Baseline regression: {len(regressions)} item(s) flagged (baseline {baseline.get('path')})")
        for item in regressions:
            lines.append(f"  - [{str(item.get('status')).upper()}] {item.get('metric')}: {item.get('message')}")
    if baseline.get("saved"):
        lines.append(f"Baseline saved: {baseline.get('saved')}")
    vlm = report.get("vlm") or {}
    if vlm.get("requested"):
        lines.append("")
        lines.append(f"VLM shadow review: {vlm.get('status')} {vlm.get('reason') or ''}".rstrip())
    suspicion = report.get("config_suspicion") or []
    diagnosis = report.get("config_diagnosis") or {}
    if suspicion or diagnosis.get("stop_retrying"):
        lines.append("")
        lines.append(
            f"Configuration diagnosis: {len(suspicion)} suspicion(s) · "
            f"stop_retrying={bool(diagnosis.get('stop_retrying'))} · "
            f"next_step={diagnosis.get('next_step') or 'none'}"
        )
        if diagnosis.get("summary"):
            lines.append(f"  {diagnosis.get('summary')}")
        for item in suspicion:
            lines.append(
                f"  - [{str(item.get('severity')).upper()}] {item.get('area')}/{item.get('code')}: "
                f"{item.get('message')}"
            )
            if item.get("suggested_fix"):
                lines.append(f"      fix: {item.get('suggested_fix')}")
    artifacts = report.get("artifacts") or {}
    if artifacts.get("json") or artifacts.get("html"):
        lines.append("")
        if artifacts.get("json"):
            lines.append(f"JSON report  : {artifacts['json']}")
        if artifacts.get("html"):
            lines.append(f"HTML report  : {artifacts['html']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# HTML report
# ---------------------------------------------------------------------------


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _badge(status: Any) -> str:
    key = str(status or QAStatus.SKIP.value).lower()
    label = _STATUS_LABELS.get(key, key.upper())
    return f'<span class="badge {key}">{_esc(label)}</span>'


def _fmt(value: Any, kind: str = "text") -> str:
    if value is None or value == "":
        return "—"
    if kind == "status":
        return _badge(value)
    if kind == "bool":
        return "yes" if bool(value) else "no"
    if kind == "signed" and isinstance(value, (int, float)):
        return f"{float(value):+.3f}"
    if kind == "num" and isinstance(value, (int, float)):
        return f"{float(value):.3f}".rstrip("0").rstrip(".")
    if kind == "pct" and isinstance(value, (int, float)):
        return f"{float(value):.3f}"
    if isinstance(value, (dict, list)):
        return f'<code class="json">{_esc(json.dumps(json_safe(value), ensure_ascii=False))}</code>'
    return _esc(value)


def _check_table(checks: list[dict[str, Any]]) -> str:
    if not checks:
        return '<p class="muted">No checks in this layer.</p>'
    rows = []
    for check in checks:
        rows.append(
            "<tr>"
            f"<td>{_badge(check.get('status'))}</td>"
            f"<td><code>{_esc(check.get('id'))}</code><div class=\"muted\">{_esc(check.get('name'))}</div></td>"
            f"<td>{_fmt(check.get('expected'))}</td>"
            f"<td>{_fmt(check.get('actual'))}</td>"
            f"<td>{_fmt(check.get('tolerance'))}</td>"
            f"<td class=\"tc\">{_esc(check.get('timecode') or '—')}</td>"
            f"<td>{_esc(check.get('message'))}</td>"
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table><thead><tr>'
        "<th>Status</th><th>Check</th><th>Expected</th><th>Actual</th><th>Tolerance</th>"
        "<th>Timecode</th><th>Message</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


def _event_table(rows: list[dict[str, Any]], columns: list[tuple[str, str, str]]) -> str:
    if not rows:
        return '<p class="muted">No rows.</p>'
    head = "".join(f"<th>{_esc(label)}</th>" for _key, label, _kind in columns)
    body = []
    for row in rows:
        cells = "".join(f"<td>{_fmt(row.get(key), kind)}</td>" for key, _label, kind in columns)
        body.append(f"<tr>{cells}</tr>")
    return (
        '<div class="table-wrap"><table class="events"><thead><tr>'
        + head
        + "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table></div>"
    )


def _render_events(events: dict[str, Any]) -> str:
    parts: list[str] = []
    cuts = events.get("cuts") or {}
    parts.append("<h3>Scene cuts</h3>")
    parts.append(
        f'<p class="muted">Detector: <code>{_esc(cuts.get("detector"))}</code> · '
        f'tolerance: {_esc(cuts.get("tolerance_sec"))}s · detected cuts: {len(cuts.get("detected") or [])}'
        f'{" · error: " + _esc(cuts.get("error")) if cuts.get("error") else ""}</p>'
    )
    parts.append(
        _event_table(
            cuts.get("rows") or [],
            [
                ("status", "Status", "status"),
                ("id", "ID", "text"),
                ("expected_timecode", "Expected", "text"),
                ("detected_timecode", "Detected", "text"),
                ("offset_sec", "Offset (s)", "signed"),
                ("offset_frames", "Offset (frames)", "num"),
                ("transition", "Transition", "text"),
                ("message", "Message", "text"),
            ],
        )
    )
    subtitles = events.get("subtitles") or {}
    parts.append("<h3>Subtitles</h3>")
    parts.append(
        f'<p class="muted">Mode: <code>{_esc(subtitles.get("mode"))}</code> · source: '
        f'<code>{_esc(subtitles.get("source"))}</code>'
        + (f' · path: <code>{_esc(subtitles.get("path"))}</code>' if subtitles.get("path") else "")
        + "</p>"
    )
    parts.append(
        _event_table(
            subtitles.get("rows") or [],
            [
                ("status", "Status", "status"),
                ("id", "ID", "text"),
                ("expected_timecode", "Expected", "text"),
                ("actual_timecode", "Actual", "text"),
                ("start_offset_sec", "Start Δ (s)", "signed"),
                ("end_offset_sec", "End Δ (s)", "signed"),
                ("text_similarity", "Similarity", "pct"),
                ("expected_text", "Expected text", "text"),
                ("actual_text", "Actual text", "text"),
                ("message", "Message", "text"),
            ],
        )
    )
    audio_events = events.get("audio_events") or {}
    parts.append("<h3>Audio events</h3>")
    parts.append(
        _event_table(
            audio_events.get("rows") or [],
            [
                ("status", "Status", "status"),
                ("id", "ID", "text"),
                ("kind", "Kind", "text"),
                ("expected_timecode", "Expected", "text"),
                ("actual_timecode", "Actual activity", "text"),
                ("start_offset_sec", "Start Δ (s)", "signed"),
                ("end_offset_sec", "End Δ (s)", "signed"),
                ("start_boundary_verified", "Start verified", "bool"),
                ("end_boundary_verified", "End verified", "bool"),
                ("message", "Message", "text"),
            ],
        )
    )
    audio_sync = events.get("audio_sync") or {}
    parts.append("<h3>Coarse A/V sync (voice onset)</h3>")
    parts.append(
        _event_table(
            audio_sync.get("rows") or [],
            [
                ("status", "Status", "status"),
                ("id", "ID", "text"),
                ("expected_timecode", "Expected start", "text"),
                ("onset_timecode", "Detected onset", "text"),
                ("offset_sec", "Offset (s)", "signed"),
                ("tolerance_sec", "Tolerance (s)", "num"),
                ("message", "Message", "text"),
            ],
        )
    )
    asr = events.get("asr") or {}
    parts.append("<h3>ASR dialogue alignment</h3>")
    parts.append(
        f'<p class="muted">Status: <code>{_esc(asr.get("status"))}</code>'
        + (f' · model: <code>{_esc(asr.get("model"))}</code>' if asr.get("model") else "")
        + (f' · reason: {_esc(asr.get("reason"))}' if asr.get("reason") else "")
        + "</p>"
    )
    parts.append(
        _event_table(
            asr.get("rows") or [],
            [
                ("status", "Status", "status"),
                ("id", "ID", "text"),
                ("expected_timecode", "Expected", "text"),
                ("actual_timecode", "Actual", "text"),
                ("offset_sec", "Offset (s)", "signed"),
                ("similarity", "Similarity", "pct"),
                ("wer", "WER", "pct"),
                ("expected_text", "Expected text", "text"),
                ("actual_text", "Actual text", "text"),
                ("message", "Message", "text"),
            ],
        )
    )
    return "".join(parts)


def _render_thumbnails(thumbnails: list[dict[str, Any]]) -> str:
    if not thumbnails:
        return '<p class="muted">No thumbnails extracted (ffmpeg unavailable or extraction failed).</p>'
    cards = []
    for item in thumbnails:
        data_uri = item.get("data_uri")
        if not data_uri:
            continue
        cards.append(
            '<figure class="thumb">'
            f'<img src="{_esc(data_uri)}" alt="frame at {_esc(item.get("timecode"))}" loading="lazy">'
            f'<figcaption>{_esc(item.get("timecode"))}</figcaption>'
            "</figure>"
        )
    if not cards:
        return '<p class="muted">No thumbnails available.</p>'
    return '<div class="thumb-grid">' + "".join(cards) + "</div>"


def _render_vlm(vlm: dict[str, Any]) -> str:
    if not vlm.get("requested"):
        return '<p class="muted">VLM shadow review not requested (use <code>--vlm-review</code> with an API key).</p>'
    if vlm.get("status") in ("skipped", "error"):
        return f'<p>{_badge("warn" if vlm.get("status") == "error" else "skip")} {_esc(vlm.get("reason"))}</p>'
    summary = vlm.get("summary") or {}
    parts = [
        f'<p>{_badge("pass" if vlm.get("status") == "ok" else "warn")} status: <code>{_esc(vlm.get("status"))}</code> · '
        f'model: <code>{_esc(vlm.get("model"))}</code> · mean: <strong>{_esc(summary.get("mean_score"))}</strong> · '
        f'min: {_esc(summary.get("min_score"))}</p>'
    ]
    rubric_ids = [item.get("id") for item in (vlm.get("rubric") or []) if isinstance(item, dict)]
    rows = []
    for segment in vlm.get("segments") or []:
        scores = segment.get("scores") or {}
        cells = "".join(f"<td>{_esc(scores.get(item_id, '—'))}</td>" for item_id in rubric_ids)
        rows.append(
            "<tr>"
            f"<td>{_esc(segment.get('index'))}</td>"
            f"<td class=\"tc\">{_esc(segment.get('start_sec'))} – {_esc(segment.get('end_sec'))}</td>"
            f"{cells}"
            f"<td>{_esc(segment.get('score', '—'))}</td>"
            f"<td>{_esc(segment.get('notes') or segment.get('error') or '')}</td>"
            "</tr>"
        )
    head = "".join(f"<th>{_esc(item_id)}</th>" for item_id in rubric_ids)
    parts.append(
        '<div class="table-wrap"><table class="events"><thead><tr><th>#</th><th>Segment (s)</th>'
        f"{head}<th>Mean</th><th>Notes</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )
    rubric_desc = "".join(
        f"<li><code>{_esc(item.get('id'))}</code>: {_esc(item.get('description'))}</li>"
        for item in (vlm.get("rubric") or [])
        if isinstance(item, dict)
    )
    parts.append(f"<details><summary>Rubric</summary><ul>{rubric_desc}</ul></details>")
    return "".join(parts)


def _render_baseline(baseline: dict[str, Any]) -> str:
    if not baseline.get("compared") and not baseline.get("saved"):
        return '<p class="muted">No baseline requested.</p>'
    parts: list[str] = []
    if not baseline.get("compared"):
        parts.append('<p class="muted">No baseline comparison in this run.</p>')
        if baseline.get("saved"):
            parts.append(f"<p>Saved baseline: <code>{_esc(baseline.get('saved'))}</code></p>")
        return "".join(parts)
    metrics = baseline.get("metrics") or {}
    base_metrics = metrics.get("baseline") or {}
    curr_metrics = metrics.get("current") or {}
    deltas = metrics.get("deltas") or {}
    rows = []
    for key in ("duration_sec", "frame_count", "cut_count", "integrated_lufs", "true_peak_db", "score", "status"):
        rows.append(
            "<tr>"
            f"<td><code>{_esc(key)}</code></td>"
            f"<td>{_esc(base_metrics.get(key))}</td>"
            f"<td>{_esc(curr_metrics.get(key))}</td>"
            f"<td>{_esc(deltas.get(key) if key in deltas else '—')}</td>"
            "</tr>"
        )
    parts.append(
        f'<p>Baseline: <code>{_esc(baseline.get("path"))}</code>'
        f' · reference: <code>{_esc(baseline.get("reference_path") or "—")}</code>'
        f' · kind: <code>{_esc(baseline.get("reference_kind") or "—")}</code></p>'
    )
    integrity = baseline.get("reference_integrity")
    if isinstance(integrity, dict):
        integrity_status = integrity.get("status")
        badge_status = {
            "ok": "pass",
            "invalid": "fail",
            "self_reference": "fail",
            "missing": "warn",
            "unverified": "warn",
        }.get(str(integrity_status), "skip")
        parts.append(
            f'<p>Reference integrity: {_badge(badge_status)} '
            f'status: <code>{_esc(integrity_status)}</code> · {_esc(integrity.get("message"))}</p>'
        )
    parts.append(
        '<div class="table-wrap"><table class="events"><thead><tr><th>Metric</th><th>Baseline</th>'
        "<th>Current</th><th>Delta</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )
    regressions = baseline.get("regressions") or []
    if regressions:
        parts.append("<h3>Degradations / regressions</h3>")
        parts.append(
            _event_table(
                regressions,
                [
                    ("status", "Status", "status"),
                    ("metric", "Metric", "text"),
                    ("baseline", "Baseline", "text"),
                    ("current", "Current", "text"),
                    ("delta", "Delta", "text"),
                    ("tolerance", "Tolerance", "text"),
                    ("message", "Message", "text"),
                ],
            )
        )
    segment_metrics = baseline.get("segment_metrics") or []
    if segment_metrics:
        parts.append("<h3>Per-segment VMAF / PSNR</h3>")
        parts.append(
            _event_table(
                segment_metrics,
                [
                    ("status", "Status", "status"),
                    ("index", "Segment", "text"),
                    ("timecode", "Range", "text"),
                    ("current_vmaf", "VMAF", "num"),
                    ("baseline_vmaf", "Baseline VMAF", "num"),
                    ("vmaf_delta", "VMAF Δ", "signed"),
                    ("current_psnr_db", "PSNR", "num"),
                    ("baseline_psnr_db", "Baseline PSNR", "num"),
                    ("psnr_delta", "PSNR Δ", "signed"),
                    ("message", "Message", "text"),
                ],
            )
        )
    if baseline.get("notes"):
        parts.append(
            "<ul class=\"muted\">" + "".join(f"<li>{_esc(note)}</li>" for note in baseline["notes"]) + "</ul>"
        )
    if baseline.get("saved"):
        parts.append(f"<p>Saved baseline: <code>{_esc(baseline.get('saved'))}</code></p>")
    return "".join(parts)


def render_html_report(report: dict[str, Any], thumbnails: list[dict[str, Any]] | None = None) -> str:
    status = report.get("status")
    summary = report.get("summary") or {}
    layer_cards = []
    for layer in (config.LAYER_TECHNICAL, config.LAYER_STRUCTURE, config.LAYER_REVIEW, config.LAYER_BASELINE):
        layer_info = (report.get("layers") or {}).get(layer) or {}
        counts = layer_info.get("counts") or {}
        layer_cards.append(
            '<div class="layer-card">'
            f'<div class="layer-head">{_badge(layer_info.get("status"))} <strong>{_esc(layer_info.get("title") or layer)}</strong></div>'
            f'<div class="layer-score">Score: {_esc(layer_info.get("score") if layer_info.get("score") is not None else "—")}</div>'
            f'<div class="muted">pass {counts.get("pass", 0)} · fail {counts.get("fail", 0)} · '
            f'warn {counts.get("warn", 0)} · skip {counts.get("skip", 0)}</div>'
            "</div>"
        )
    issues = report.get("issues") or []
    issue_items = []
    for issue in issues:
        tc = f' <span class="tc">{_esc(issue.get("timecode"))}</span>' if issue.get("timecode") else ""
        issue_items.append(
            f'<li>{_badge(issue.get("severity"))} <code>{_esc(issue.get("layer"))}/{_esc(issue.get("check_id"))}</code>'
            f"{tc} — {_esc(issue.get('message'))}</li>"
        )
    issues_html = (
        '<ul class="issues">' + "".join(issue_items) + "</ul>"
        if issue_items
        else '<p class="muted">No issues.</p>'
    )
    suspicion = report.get("config_suspicion") or []
    diagnosis = report.get("config_diagnosis") or {}
    suspicion_items = []
    for item in suspicion:
        evidence = json.dumps(item.get("evidence") or {}, ensure_ascii=False, sort_keys=True)
        suspicion_items.append(
            "<li>"
            + _badge(item.get("severity"))
            + f" <code>{_esc(item.get('area'))}/{_esc(item.get('code'))}</code> — "
            + _esc(item.get("message"))
            + (
                f'<div class="muted">fix: {_esc(item.get("suggested_fix"))}</div>'
                if item.get("suggested_fix")
                else ""
            )
            + f'<div class="muted"><code class="json">{_esc(evidence)}</code></div>'
            + "</li>"
        )
    suspicion_html = (
        (
            f'<p class="muted">stop_retrying={_esc(bool(diagnosis.get("stop_retrying")))} · '
            f'next_step={_esc(diagnosis.get("next_step") or "none")} · '
            f'{_esc(diagnosis.get("summary") or "")}</p>'
            + '<ul class="issues">'
            + "".join(suspicion_items)
            + "</ul>"
        )
        if suspicion_items
        else '<p class="muted">No configuration suspicion detected.</p>'
    )
    events = report.get("events") or {}
    video = report.get("video") or {}
    media = video.get("media") or {}
    v_format = " · ".join(
        str(item)
        for item in (
            media.get("format_name"),
            (media.get("video") or {}).get("codec_name"),
            (
                f"{(media.get('video') or {}).get('width')}x{(media.get('video') or {}).get('height')}"
                if media.get("video")
                else None
            ),
            (media.get("video") or {}).get("fps"),
            (media.get("audio") or {}).get("codec_name") if media.get("audio") else "no audio",
        )
        if item not in (None, "")
    )
    expected = report.get("expected") or {}
    baseline = report.get("baseline") or {}
    html_doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tela Studio Video QA — {_esc(Path(video.get("path") or "video").name)}</title>
<style>
:root {{ --bg:#0f1419; --panel:#171f27; --panel2:#1d2833; --text:#e6edf3; --muted:#8b9bab;
  --pass:#2ea043; --fail:#f85149; --warn:#d29922; --skip:#6e7681; --border:#2b3947; --accent:#58a6ff; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--text); font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif; }}
header {{ padding:24px 32px; background:linear-gradient(135deg,#13202c,#1c2f42); border-bottom:1px solid var(--border); }}
h1 {{ margin:0 0 8px; font-size:22px; }}
h2 {{ margin:28px 0 12px; font-size:18px; border-bottom:1px solid var(--border); padding-bottom:6px; }}
h3 {{ margin:20px 0 8px; font-size:15px; color:#c9d8e6; }}
main {{ padding:24px 32px 48px; max-width:1600px; margin:0 auto; }}
.muted {{ color:var(--muted); font-size:12px; }}
.badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-weight:700; font-size:11px; letter-spacing:.03em; }}
.badge.pass {{ background:rgba(46,160,67,.2); color:#56d364; border:1px solid var(--pass); }}
.badge.fail {{ background:rgba(248,81,73,.2); color:#ff7b72; border:1px solid var(--fail); }}
.badge.warn {{ background:rgba(210,153,34,.2); color:#e3b341; border:1px solid var(--warn); }}
.badge.skip {{ background:rgba(110,118,129,.2); color:#a8b3bf; border:1px solid var(--skip); }}
.overview {{ display:flex; flex-wrap:wrap; gap:16px; align-items:stretch; margin-bottom:8px; }}
.hero {{ background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:18px 22px; min-width:240px; }}
.hero .score {{ font-size:44px; font-weight:800; line-height:1.1; }}
.hero .big {{ font-size:18px; font-weight:700; margin:6px 0; }}
.layer-cards {{ display:flex; flex-wrap:wrap; gap:12px; margin:16px 0; }}
.layer-card {{ background:var(--panel); border:1px solid var(--border); border-radius:10px; padding:12px 16px; min-width:230px; flex:1; }}
.layer-head {{ display:flex; gap:8px; align-items:center; margin-bottom:4px; }}
.layer-score {{ font-size:12px; color:var(--muted); }}
.meta {{ background:var(--panel); border:1px solid var(--border); border-radius:10px; padding:12px 16px; margin:12px 0; }}
.meta code {{ color:#9ecbff; }}
.table-wrap {{ overflow-x:auto; border:1px solid var(--border); border-radius:10px; background:var(--panel); }}
table {{ border-collapse:collapse; width:100%; font-size:12.5px; }}
th, td {{ text-align:left; padding:8px 10px; border-bottom:1px solid var(--border); vertical-align:top; }}
th {{ background:var(--panel2); color:#c9d8e6; font-weight:600; white-space:nowrap; position:sticky; top:0; }}
tr:last-child td {{ border-bottom:none; }}
td.tc {{ white-space:nowrap; font-variant-numeric:tabular-nums; color:#b7c7d6; }}
code {{ font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:12px; }}
code.json {{ white-space:pre-wrap; word-break:break-word; }}
.issues {{ list-style:none; padding:0; margin:0; }}
.issues li {{ padding:7px 10px; margin-bottom:6px; background:var(--panel); border:1px solid var(--border); border-radius:8px; }}
.thumb-grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(220px,1fr)); gap:12px; }}
figure.thumb {{ margin:0; background:var(--panel); border:1px solid var(--border); border-radius:10px; overflow:hidden; }}
figure.thumb img {{ display:block; width:100%; height:auto; }}
figure.thumb figcaption {{ padding:6px 10px; font-size:12px; color:var(--muted); font-variant-numeric:tabular-nums; }}
details {{ margin:12px 0; }}
summary {{ cursor:pointer; color:var(--accent); }}
pre {{ background:var(--panel); border:1px solid var(--border); border-radius:8px; padding:12px; overflow:auto; font-size:12px; }}
footer {{ color:var(--muted); font-size:12px; margin-top:32px; border-top:1px solid var(--border); padding-top:12px; }}
@media print {{ body {{ background:#fff; color:#111; }} .table-wrap, .hero, .layer-card, .meta, .issues li {{ background:#fff; }} }}
</style>
</head>
<body>
<header>
  <h1>Tela Studio Video QA Report</h1>
  <div class="muted">{_esc(video.get("path"))} · generated {_esc(report.get("generated_at"))} · {_esc(report.get("tool", {}).get("name"))} {_esc(report.get("tool", {}).get("version"))}</div>
</header>
<main>
  <section class="overview">
    <div class="hero">
      <div>{_badge(status)}</div>
      <div class="score">{_esc(report.get("score"))}<span class="muted"> / 100</span></div>
      <div class="big">{_STATUS_LABELS.get(status, str(status).upper())}</div>
      <div class="muted">hard failures {summary.get("hard_failure_count", 0)} · warnings {summary.get("warning_count", 0)} · skipped {summary.get("skip_count", 0)}</div>
    </div>
    <div class="meta" style="flex:1; min-width:320px;">
      <div><strong>Video:</strong> <code>{_esc(v_format or "—")}</code></div>
      <div><strong>Duration:</strong> {_esc(video.get("duration_sec"))}s · <strong>Size:</strong> {_esc(video.get("size_bytes"))} bytes</div>
      <div><strong>SHA-256:</strong> <code>{_esc(video.get("sha256"))}</code></div>
      <div><strong>Expected spec:</strong> <code>{_esc(expected.get("source_format"))}</code> {_esc(expected.get("source_path") or "(none)")}</div>
      <div><strong>Expected duration:</strong> {_esc(expected.get("duration_sec"))}s · shots {expected.get("shots")} · subtitles {expected.get("subtitles")} · audio events {expected.get("audio_events")}</div>
      {('<div class="muted">Spec notes: ' + _esc("; ".join(expected.get("notes") or [])) + "</div>") if expected.get("notes") else ""}
    </div>
  </section>
  <section class="layer-cards">
    {"".join(layer_cards)}
  </section>

  <h2>Issues</h2>
  {issues_html}

  <h2>Configuration diagnosis (config_suspicion)</h2>
  {suspicion_html}

  <h2>Layer 1 · Technical checks</h2>
  {_check_table((report.get("layers") or {}).get(config.LAYER_TECHNICAL, {}).get("checks") or [])}

  <h2>Layer 2 · Edit structure reconciliation</h2>
  {_check_table((report.get("layers") or {}).get(config.LAYER_STRUCTURE, {}).get("checks") or [])}
  {_render_events(events)}

  <h2>Layer 3 · Review report &amp; VLM shadow review</h2>
  {_check_table((report.get("layers") or {}).get(config.LAYER_REVIEW, {}).get("checks") or [])}
  <h3>Thumbnail wall</h3>
  {_render_thumbnails(thumbnails or [])}
  <h3>VLM shadow review</h3>
  {_render_vlm(report.get("vlm") or {})}

  <h2>Layer 4 · Regression baseline</h2>
  {_check_table((report.get("layers") or {}).get(config.LAYER_BASELINE, {}).get("checks") or [])}
  {_render_baseline(baseline if isinstance(baseline, dict) else {})}

  <h2>Configuration &amp; limitations</h2>
  <details><summary>Thresholds used for this run</summary><pre>{_esc(json.dumps(report.get("thresholds") or {}, ensure_ascii=False, indent=2, sort_keys=True))}</pre></details>
  <details><summary>Known limitations</summary><ul>{"".join(f"<li>{_esc(item)}</li>" for item in (report.get("limitations") or []))}</ul></details>

  <footer>
    Self-contained report (inline CSS + base64 thumbnails, no external resources). Generated by {_esc(report.get("tool", {}).get("name"))} {_esc(report.get("tool", {}).get("version"))}.
  </footer>
</main>
</body>
</html>
"""
    return html_doc


def write_reports(
    report: dict[str, Any],
    *,
    out_dir: str | Path,
    thumbnails: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    json_path = (target / "qa_report.json").resolve()
    html_path = (target / "qa_report.html").resolve()
    report.setdefault("artifacts", {})
    report["artifacts"] = {"json": str(json_path), "html": str(html_path)}
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf8")
    html_path.write_text(render_html_report(report, thumbnails=thumbnails), encoding="utf8")
    return {"json": str(json_path), "html": str(html_path)}
