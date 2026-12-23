"""Tela Studio video acceptance pipeline (technical + structure + review + baseline)."""

from __future__ import annotations

from .config import TOOL_NAME, TOOL_VERSION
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
    "load_spec",
    "outcome_signature",
    "outcome_tokens",
    "render_html_report",
    "render_text_summary",
    "run_qa",
    "should_stop_seed_retry",
    "write_reports",
]
