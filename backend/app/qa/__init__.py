"""Tela Studio video acceptance pipeline (technical + structure + review + baseline)."""

from __future__ import annotations

from .config import TOOL_NAME, TOOL_VERSION
from .models import CheckResult, ExpectedSpec, QAError, QAStatus, Thresholds
from .pipeline import QARun, run_qa
from .report import build_report_dict, render_html_report, render_text_summary, write_reports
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
    "Thresholds",
    "build_report_dict",
    "load_spec",
    "render_html_report",
    "render_text_summary",
    "run_qa",
    "write_reports",
]
