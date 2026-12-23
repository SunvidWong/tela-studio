"""CLI entry point: ``python -m app.qa`` (or ``tela-video-qa``)."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from . import config
from .ffmpeg import Tooling
from .models import ExpectedSpec, QAError, Thresholds
from .pipeline import run_qa
from .report import build_report_dict, render_text_summary, write_reports
from .spec import default_spec, load_spec


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=config.TOOL_NAME,
        description=(
            "Tela Studio video acceptance pipeline: technical checks, edit-structure reconciliation, "
            "self-contained HTML review report and regression baseline."
        ),
    )
    parser.add_argument("video", nargs="?", help="delivered video file (mp4/mov/etc.)")
    parser.add_argument(
        "-e",
        "--expected",
        dest="expected",
        help="expected spec JSON/YAML (generic schema, Tela Resolve export, or delivery manifest)",
    )
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON report to stdout")
    parser.add_argument("--out-dir", help="directory for qa_report.json and qa_report.html (default: ./<video>_qa)")
    parser.add_argument(
        "--thumbnails",
        type=int,
        default=config.DEFAULT_THUMBNAIL_COUNT,
        help=f"number of timeline thumbnails embedded in HTML (default {config.DEFAULT_THUMBNAIL_COUNT}; 0 disables)",
    )
    parser.add_argument(
        "--subtitles",
        help="observed sidecar subtitle file (SRT/ASS) used as actual subtitles (never the expected file)",
    )
    parser.add_argument(
        "--subtitles-mode",
        choices=["auto", "embedded", "sidecar", "burned_in", "none"],
        help="override spec subtitles_mode",
    )
    parser.add_argument(
        "--cut-detector",
        choices=["auto", "scenedetect", "scdet", "framediff"],
        default="auto",
        help="scene cut detector (default: auto → PySceneDetect if installed, else ffmpeg scdet, else frame diff)",
    )
    parser.add_argument("--baseline", help="baseline manifest JSON to compare against")
    parser.add_argument("--save-baseline", help="write a baseline manifest JSON for this run")
    parser.add_argument("--reference", help="reference video for per-segment VMAF/PSNR (baseline/regression)")
    parser.add_argument(
        "--sidecar",
        help="render sidecar JSON (tela.render.sidecar/1) used for config-level diagnosis",
    )
    parser.add_argument(
        "--preset-config",
        help="tela preset file used for config-level diagnosis (LoRA/steps/spark checks)",
    )
    parser.add_argument(
        "--prompt-file",
        help="prompt text file used for config-level diagnosis (trigger/stable phrases/audio cues)",
    )
    parser.add_argument("--vlm-review", action="store_true", help="run optional VLM shadow review (needs API key)")
    parser.add_argument("--skip-asr", action="store_true", help="skip optional ASR dialogue alignment")
    parser.add_argument("--fail-on-warn", action="store_true", help="treat warnings as CI failures")
    parser.add_argument("--duration-tolerance", type=float, help="override duration tolerance in seconds")
    parser.add_argument("--cut-tolerance-frames", type=float, help="override cut tolerance in frames")
    parser.add_argument("--cut-tolerance-sec", type=float, help="override cut tolerance in seconds")
    parser.add_argument(
        "--scdet-threshold",
        type=float,
        help="primary ffmpeg scdet scene-change score threshold (default 10.0)",
    )
    parser.add_argument(
        "--scdet-low-threshold",
        type=float,
        help="lower scdet threshold used to collect near-threshold cut candidates for confirmation (default 5.0)",
    )
    parser.add_argument(
        "--cut-confirm-ssim-drop",
        type=float,
        help="minimum frame-to-frame SSIM drop that confirms a near-threshold cut candidate (default 0.03)",
    )
    parser.add_argument(
        "--cut-confirm-frame-diff",
        type=float,
        help="minimum frame-to-frame mean difference that confirms a near-threshold cut candidate (default 0.05)",
    )
    parser.add_argument(
        "--cut-confirm-local-ratio",
        type=float,
        help="candidate frame change must be this many times its surrounding background median (default 3.0)",
    )
    parser.add_argument(
        "--frame-diff-threshold",
        type=float,
        help="primary framediff detector threshold (0-1, default 0.2)",
    )
    parser.add_argument(
        "--frame-diff-low-threshold",
        type=float,
        help="lower framediff threshold for SSIM-confirmed candidates (0-1, default 0.02)",
    )
    parser.add_argument("--loudness-target", type=float, help="override target integrated loudness (LUFS)")
    parser.add_argument("--loudness-tolerance", type=float, help="override loudness tolerance (LU)")
    parser.add_argument("--true-peak-max", type=float, help="override max true peak (dBTP)")
    parser.add_argument("--ffmpeg", help="ffmpeg binary path (default: TELA_FFMPEG or PATH)")
    parser.add_argument("--ffprobe", help="ffprobe binary path (default: TELA_FFPROBE or PATH)")
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="per-command ffmpeg/ffprobe timeout in seconds (default 120; raise it for long videos)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {config.TOOL_VERSION}")
    return parser


def _apply_threshold_overrides(spec: ExpectedSpec, args: argparse.Namespace) -> Thresholds:
    updates: dict[str, Any] = {}
    for arg_name, field_name in (
        ("duration_tolerance", "duration_tolerance_sec"),
        ("cut_tolerance_frames", "cut_tolerance_frames"),
        ("cut_tolerance_sec", "cut_tolerance_sec"),
        ("scdet_threshold", "scdet_threshold"),
        ("scdet_low_threshold", "scdet_low_threshold"),
        ("cut_confirm_ssim_drop", "cut_confirm_ssim_drop"),
        ("cut_confirm_frame_diff", "cut_confirm_frame_diff"),
        ("cut_confirm_local_ratio", "cut_confirm_local_ratio"),
        ("frame_diff_threshold", "frame_diff_threshold"),
        ("frame_diff_low_threshold", "frame_diff_low_threshold"),
        ("loudness_target", "loudness_target_lufs"),
        ("loudness_tolerance", "loudness_tolerance_lu"),
        ("true_peak_max", "true_peak_max_db"),
    ):
        value = getattr(args, arg_name, None)
        if value is not None:
            updates[field_name] = value
    if not updates:
        return spec.thresholds
    data = spec.thresholds.model_dump()
    data.update(updates)
    return Thresholds.model_validate(data)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.video and not args.expected:
        print(
            "error: video path is required (or pass --expected with a Tela delivery manifest containing a video path)",
            file=sys.stderr,
        )
        return config.EXIT_ERROR

    if args.expected:
        try:
            loaded = load_spec(args.expected)
        except QAError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return config.EXIT_ERROR
        spec = loaded.spec
        spec_info = {
            "source_path": loaded.source_path,
            "source_format": loaded.source_format,
            "notes": loaded.notes,
        }
        video_path = args.video or loaded.suggested_video_path
    else:
        loaded = default_spec()
        spec = loaded.spec
        spec_info = {"source_path": None, "source_format": loaded.source_format, "notes": loaded.notes}
        video_path = args.video

    if not video_path:
        print("error: no video path provided and the expected spec does not point to a video", file=sys.stderr)
        return config.EXIT_ERROR

    try:
        thresholds = _apply_threshold_overrides(spec, args)
    except ValidationError as exc:
        print(f"error: invalid threshold override: {exc}", file=sys.stderr)
        return config.EXIT_ERROR
    if args.timeout is not None:
        if (
            not math.isfinite(args.timeout)
            or args.timeout <= 0
            or args.timeout > config.MAX_TIMEOUT_SEC
        ):
            print(
                f"error: --timeout must be a finite number between 0 and {config.MAX_TIMEOUT_SEC:.0f} seconds",
                file=sys.stderr,
            )
            return config.EXIT_ERROR

    tooling = Tooling(
        ffmpeg=args.ffmpeg,
        ffprobe=args.ffprobe,
        timeout_sec=args.timeout if args.timeout is not None else config.DEFAULT_TIMEOUT_SEC,
    )
    config_context: dict[str, Any] = {}
    if args.sidecar:
        try:
            config_context["sidecar"] = json.loads(Path(args.sidecar).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"error: cannot read --sidecar {args.sidecar}: {exc}", file=sys.stderr)
            return config.EXIT_ERROR
    if args.preset_config:
        config_context["preset"] = args.preset_config
    if args.prompt_file:
        try:
            config_context["prompt"] = Path(args.prompt_file).read_text(encoding="utf-8")
        except OSError as exc:
            print(f"error: cannot read --prompt-file {args.prompt_file}: {exc}", file=sys.stderr)
            return config.EXIT_ERROR
    try:
        run = run_qa(
            video_path,
            spec,
            spec_info=spec_info,
            thresholds=thresholds,
            tooling=tooling,
            cut_detector=args.cut_detector,
            subtitle_path=args.subtitles,
            subtitle_mode=args.subtitles_mode,
            thumbnail_count=args.thumbnails,
            enable_thumbnails=args.thumbnails > 0,
            run_asr=not args.skip_asr,
            vlm_review=args.vlm_review,
            baseline_path=args.baseline,
            save_baseline_path=args.save_baseline,
            reference_path=args.reference,
            config_context=config_context or None,
        )
    except QAError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return config.EXIT_ERROR
    except Exception as exc:  # keep CLI exit codes structured
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return config.EXIT_ERROR

    out_dir = Path(args.out_dir) if args.out_dir else (Path.cwd() / f"{Path(run.video_path).stem}_qa")
    try:
        report = build_report_dict(run)
        write_reports(report, out_dir=out_dir, thumbnails=run.thumbnails)
    except OSError as exc:
        print(f"error: could not write reports to {out_dir}: {exc}", file=sys.stderr)
        return config.EXIT_ERROR

    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    else:
        print(render_text_summary(report))

    if run.status == config.STATUS_FAIL:
        return config.EXIT_QA_FAILED
    if args.fail_on_warn and report.get("warning_count", 0) > 0:
        return config.EXIT_QA_FAILED
    return config.EXIT_OK


__all__ = ["build_parser", "main"]
