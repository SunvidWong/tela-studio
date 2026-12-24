"""Central configuration constants for the Tela Studio video QA pipeline.

Every rubric threshold lives here (or is overridable through the expected
spec's ``thresholds`` block / CLI flags).  Keeping the defaults in one module
makes the acceptance policy auditable and documented in
``docs/VIDEO_QA_PIPELINE.md``.
"""

from __future__ import annotations

from typing import Final

TOOL_NAME: Final = "tela-video-qa"
TOOL_VERSION: Final = "0.1.0"
QA_SCHEMA_VERSION: Final = 1
BASELINE_SCHEMA_VERSION: Final = 1

# Exit codes -----------------------------------------------------------------
EXIT_OK: Final = 0
EXIT_QA_FAILED: Final = 1
EXIT_ERROR: Final = 2

# Layer identifiers / labels -------------------------------------------------
LAYER_TECHNICAL: Final = "L1"
LAYER_STRUCTURE: Final = "L2"
LAYER_REVIEW: Final = "L3"
LAYER_BASELINE: Final = "L4"

LAYER_TITLES: Final = {
    LAYER_TECHNICAL: "L1 · Technical acceptance",
    LAYER_STRUCTURE: "L2 · Edit structure reconciliation",
    LAYER_REVIEW: "L3 · Review report & VLM shadow review",
    LAYER_BASELINE: "L4 · Regression baseline",
}

# Status values --------------------------------------------------------------
STATUS_PASS: Final = "pass"
STATUS_FAIL: Final = "fail"
STATUS_WARN: Final = "warn"
STATUS_SKIP: Final = "skip"

# Scoring: start at 100, subtract per non-passing check.  Skipped optional
# checks never reduce the score.  The score is informational; the CI gate is
# driven by hard failures (status == fail).
SCORE_FAIL_PENALTY: Final = 20
SCORE_WARN_PENALTY: Final = 5
SCORE_MIN: Final = 0

# Default technical / structure thresholds (overridable in the spec) ---------
DEFAULT_THRESHOLDS: Final[dict[str, object]] = {
    "duration_tolerance_sec": 0.1,
    "frame_count_tolerance": 1,
    "fps_tolerance": 0.01,
    "frame_timing_gap_ratio": 1.5,
    "max_frame_timing_anomalies": 0,
    "cut_tolerance_frames": 1.0,
    "cut_tolerance_sec": None,
    "scdet_threshold": 10.0,
    # Secondary confirmation for soft cuts: scdet is re-run at the lower
    # threshold so borderline candidates can be confirmed by an actual
    # frame-to-frame visual change (SSIM drop) instead of being reported as
    # missing cuts (issue #59).
    "scdet_low_threshold": 5.0,
    "cut_confirm_ssim_drop": 0.03,
    "cut_confirm_frame_diff": 0.05,
    "cut_confirm_local_ratio": 3.0,
    "scenedetect_threshold": 27.0,
    "frame_diff_threshold": 0.2,
    "frame_diff_low_threshold": 0.02,
    # Generic default kept at -14 LUFS for backwards compatibility.  The Tela
    # project acceptance target (see docs/AUDIO_LOUDNESS_MASTERING.md) is
    # -16 LUFS ±1 LU / true peak <= -1 dBTP: set it in the expected spec
    # ``thresholds.loudness_target_lufs`` or pass ``--loudness-target -16``.
    "loudness_target_lufs": -14.0,
    "loudness_tolerance_lu": 1.0,
    "true_peak_max_db": -1.0,
    "black_min_duration_sec": 0.5,
    "black_pixel_threshold": 0.1,
    "freeze_min_duration_sec": 0.5,
    "freeze_noise": 0.003,
    "silence_min_duration_sec": 0.5,
    "silence_noise_db": -40.0,
    "hard_fail_black": True,
    "hard_fail_freeze": False,
    "hard_fail_silence": False,
    "subtitle_tolerance_sec": 0.1,
    "subtitle_similarity_threshold": 0.6,
    "audio_event_tolerance_sec": 0.15,
    "hard_fail_audio_events": True,
    "audio_sync_tolerance_sec": 0.1,
    "audio_sync_window_sec": 0.5,
    "dialogue_similarity_threshold": 0.6,
    "dialogue_offset_tolerance_sec": 0.75,
    "hard_fail_asr": False,
    "vmaf_regression_tolerance": 2.0,
    "psnr_regression_tolerance_db": 1.0,
    "loudness_regression_tolerance_lu": 1.0,
    "true_peak_regression_tolerance_db": 1.0,
    "duration_regression_tolerance_sec": 0.1,
    "frame_count_regression_tolerance": 1,
    "cut_count_regression_tolerance": 0,
    "baseline_min_vmaf": 90.0,
    "baseline_min_psnr_db": 30.0,
    "baseline_fail_on_regression": True,
    "max_metric_segments": 8,
    "vlm_min_score": 3.0,
}

# Cut detection --------------------------------------------------------------
# Boundaries whose ``transition`` is in this set are expected to be hard cuts
# that a scene detector can find.  Other transitions (fade/dissolve/wipe) are
# reported as manual-review items instead of hard failures.
HARD_CUT_TRANSITIONS: Final = frozenset({"", "cut", "hard_cut", "hard", "none"})
SOFT_TRANSITION_TYPES: Final = frozenset({"fade", "dissolve", "wipe", "slide", "zoom", "custom"})

# Review report --------------------------------------------------------------
DEFAULT_THUMBNAIL_COUNT: Final = 8
THUMBNAIL_WIDTH: Final = 320

# Optional VLM shadow review rubric.  Scores are 1-5; the review is *shadow*
# only and never turns a hard failure into a pass.
VLM_RUBRIC: Final = (
    ("visual_quality", "Frames are clean: no blur, banding, glitching, tearing or compression artifacts."),
    ("composition", "Framing and composition look intentional; subject is not cropped awkwardly."),
    ("continuity", "Segment is visually coherent with its neighbors; no obvious jump or style break."),
    ("subtitle_legibility", "Any visible on-screen text/subtitles are legible and inside safe areas (N/A if none)."),
    ("unwanted_text_or_artifacts", "No stray watermarks, duplicated UI, stitching seams or unwanted overlays."),
)
VLM_SYSTEM_PROMPT: Final = (
    "You are a strict video QA reviewer for Tela Studio. You will see frames sampled from "
    "one timeline segment. Score each rubric item from 1 (bad) to 5 (excellent). "
    "Reply with one JSON object only, no markdown fences, in the form: "
    '{"scores": {"visual_quality": 4, "composition": 4, "continuity": 4, '
    '"subtitle_legibility": 4, "unwanted_text_or_artifacts": 5}, "notes": "short reason"}. '
    "Use the exact rubric keys. If a rubric item is not applicable (for example no subtitles), "
    "score it 4 and say so in notes."
)
VLM_ENV_API_KEYS: Final = ("TELA_QA_VLM_API_KEY", "OPENAI_API_KEY")
VLM_ENV_BASE_URL: Final = "TELA_QA_VLM_BASE_URL"
VLM_DEFAULT_BASE_URL: Final = "https://api.openai.com/v1"
VLM_ENV_MODEL: Final = "TELA_QA_VLM_MODEL"
VLM_DEFAULT_MODEL: Final = "gpt-4o-mini"
VLM_SEGMENT_COUNT: Final = 3
VLM_FRAMES_PER_SEGMENT: Final = 2
VLM_TIMEOUT_SEC: Final = 90.0

# Environment overrides for tools -------------------------------------------
FFMPEG_ENV: Final = "TELA_FFMPEG"
FFPROBE_ENV: Final = "TELA_FFPROBE"
WHISPER_MODEL_ENV: Final = "TELA_QA_WHISPER_MODEL"
WHISPER_DEFAULT_MODEL: Final = "base"

# Input sanity bounds --------------------------------------------------------
# Reject absurd manifest/spec frame counts (e.g. a 400-digit integer that would
# overflow float conversion) with a clear QAError instead of a traceback.
# 10,000,000 frames is ~115 hours at 24 fps: far beyond any real deliverable.
MAX_SANE_FRAME_COUNT: Final = 10_000_000

# Tool timeouts --------------------------------------------------------------
DEFAULT_TIMEOUT_SEC: Final = 120.0
MAX_TIMEOUT_SEC: Final = 3600.0
# VMAF/PSNR baseline comparisons can be much slower than ordinary filters and
# keep their original 180 s minimum when no explicit timeout is supplied.
METRIC_TIMEOUT_FLOOR_SEC: Final = 180.0

# Documented limitations shown in reports/docs -------------------------------
QA_LIMITATIONS: Final = (
    "Burned-in subtitles cannot be read without OCR; when no embedded subtitle stream or sidecar is "
    "available the subtitle check is a WARN/manual-review item.",
    "Audio event in/out boundaries are only measurable where a silent gap exists; continuous mixes "
    "report presence without a hard boundary verdict.",
    "Audio/video sync detection locates the first audio onset near an expected voice start; it is a "
    "coarse check (default ±0.1 s) and not a lip-sync analyser.",
    "ASR alignment requires the optional faster-whisper package; without it the check is skipped.",
    "VLM review is a shadow suggestion only, requires an API key and is never part of the hard gate.",
    "Scene detection uses PySceneDetect when installed, otherwise ffmpeg scdet, otherwise frame diff; "
    "fades/dissolves are reported for manual review.",
    "Near-threshold cut candidates are confirmed by an isolated frame-change spike (local SSIM drop and "
    "frame difference); in-shot brightness/exposure jumps can still look like soft cuts and need review.",
)
