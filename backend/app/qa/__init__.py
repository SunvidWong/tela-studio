"""Tela Studio video acceptance pipeline (technical + structure + review + baseline)."""

from __future__ import annotations

from .config import TOOL_NAME, TOOL_VERSION
from .config_diagnosis import (
    DEFAULT_STOP_AFTER_FAILURES,
    DIAGNOSIS_SCHEMA,
    diagnose_attempts,
    diagnose_config,
    is_legal_frame_count,
    load_preset,
    snap_frame_count,
)
from .models import CheckResult, ExpectedSpec, QAError, QAStatus, Thresholds
from .pipeline import QARun, run_qa
from .report import build_report_dict, render_html_report, render_text_summary, write_reports
from .retry import (
    SeedRetryDecision,
    outcome_signature,
    outcome_tokens,
    should_stop_seed_retry,
)
from .spec import LoadedSpec, load_spec

__all__ = [
    "DEFAULT_STOP_AFTER_FAILURES",
    "DIAGNOSIS_SCHEMA",
    "TOOL_NAME",
    "TOOL_VERSION",
    "CheckResult",
    "ExpectedSpec",
    "LoadedSpec",
    "QAError",
    "QARun",
    "QAStatus",
    "SeedRetryDecision",
    "Thresholds",
    "build_report_dict",
    "diagnose_attempts",
    "diagnose_config",
    "is_legal_frame_count",
    "load_preset",
    "load_spec",
    "outcome_signature",
    "outcome_tokens",
    "render_html_report",
    "render_text_summary",
    "run_qa",
    "should_stop_seed_retry",
    "snap_frame_count",
    "write_reports",
]
