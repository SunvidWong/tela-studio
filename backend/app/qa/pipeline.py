"""End-to-end QA pipeline orchestration (L1 technical → L2 structure → L3 review → L4 baseline)."""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import baseline as baseline_mod
from . import config, ffmpeg
from .models import (
    CheckResult,
    ExpectedSpec,
    QAError,
    Thresholds,
    format_timecode,
)
from .report import summarize_checks
from .structure import run_structure
from .technical import TechnicalMeasurements, run_technical
from .vlm import build_review_segments, reconcile_vlm


@dataclass
class QARun:
    video_path: str
    video_sha256: str
    video_size_bytes: int | None
    media: ffmpeg.MediaInfo
    spec: ExpectedSpec
    spec_info: dict[str, Any]
    thresholds: Thresholds
    checks: list[CheckResult] = field(default_factory=list)
    events: dict[str, Any] = field(default_factory=dict)
    measurements: TechnicalMeasurements | None = None
    detected_cuts: list[dict[str, Any]] = field(default_factory=list)
    thumbnails: list[dict[str, Any]] = field(default_factory=list)
    vlm: dict[str, Any] = field(default_factory=dict)
    baseline: dict[str, Any] = field(default_factory=dict)
    generated_at: str = ""
    # Optional render sidecar / preset / prompt metadata used by the
    # configuration diagnosis embedded in the report (see config_diagnosis).
    config_context: dict[str, Any] = field(default_factory=dict)

    @property
    def summary(self) -> dict[str, Any]:
        return summarize_checks(self.checks)

    @property
    def status(self) -> str:
        return self.summary["status"]

    @property
    def score(self) -> int:
        return self.summary["score"]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _generate_thumbnails(
    tooling: ffmpeg.Tooling,
    video_path: str,
    duration_sec: float | None,
    count: int,
    *,
    video_stream_index: int | None = None,
) -> list[dict[str, Any]]:
    if not duration_sec or duration_sec <= 0 or count <= 0 or not tooling.ffmpeg_available:
        return []
    thumbnails: list[dict[str, Any]] = []
    for index in range(count):
        timestamp = duration_sec * (index + 0.5) / count
        jpeg = ffmpeg.extract_jpeg(
            tooling,
            video_path,
            timestamp,
            stream_index=video_stream_index,
        )
        if not jpeg:
            continue
        thumbnails.append(
            {
                "index": index,
                "time_sec": round(timestamp, 3),
                "timecode": format_timecode(timestamp),
                "data_uri": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii"),
                "bytes": len(jpeg),
            }
        )
    return thumbnails


def run_qa(
    video_path: str,
    spec: ExpectedSpec | None = None,
    *,
    spec_info: dict[str, Any] | None = None,
    thresholds: Thresholds | None = None,
    tooling: ffmpeg.Tooling | None = None,
    cut_detector: str = "auto",
    subtitle_path: str | None = None,
    subtitle_mode: str | None = None,
    thumbnail_count: int = config.DEFAULT_THUMBNAIL_COUNT,
    enable_thumbnails: bool = True,
    run_asr: bool = True,
    transcriber: Any = None,
    vlm_review: bool = False,
    vlm_reviewer: Any = None,
    baseline_path: str | None = None,
    save_baseline_path: str | None = None,
    reference_path: str | None = None,
    config_context: dict[str, Any] | None = None,
) -> QARun:
    video = Path(video_path).expanduser()
    if not video.is_file():
        raise QAError(f"video file not found: {video}")
    resolved_video = str(video.resolve())
    resolved_spec = spec or ExpectedSpec()
    resolved_thresholds = thresholds or resolved_spec.thresholds
    resolved_tooling = tooling or ffmpeg.Tooling()
    if not resolved_tooling.ffprobe_available:
        raise QAError("ffprobe not found (install ffmpeg or set TELA_FFPROBE)")
    if not resolved_tooling.ffmpeg_available:
        raise QAError("ffmpeg not found (install ffmpeg or set TELA_FFMPEG)")
    if reference_path:
        reference = Path(reference_path).expanduser()
        if not reference.is_file():
            raise QAError(f"reference video not found: {reference}")
        reference_path = str(reference.resolve())
    reference_sha256: str | None = None
    reference_size_bytes: int | None = None
    if reference_path:
        reference_sha256 = baseline_mod.file_sha256(reference_path)
        try:
            reference_size_bytes = Path(reference_path).stat().st_size
        except OSError:
            reference_size_bytes = None
    media = ffmpeg.probe_media(resolved_tooling, resolved_video)
    if not media.ok:
        raise QAError(f"cannot probe video {resolved_video}: {media.error}")
    try:
        video_sha256 = _sha256_file(video)
        video_size_bytes = video.stat().st_size
    except OSError as exc:
        raise QAError(f"cannot read video {resolved_video}: {exc}") from exc

    technical_checks, measurements = run_technical(
        resolved_spec,
        resolved_thresholds,
        resolved_tooling,
        media,
        video_path=resolved_video,
    )
    structure_checks, events, detected_cuts = run_structure(
        resolved_spec,
        resolved_thresholds,
        resolved_tooling,
        media,
        measurements,
        video_path=resolved_video,
        cut_detector_mode=cut_detector,
        subtitle_path=subtitle_path,
        subtitle_mode=subtitle_mode,
        transcriber=transcriber,
        run_asr=run_asr,
    )
    checks: list[CheckResult] = list(technical_checks) + list(structure_checks)

    # Layer 4: baseline comparison (uses metrics from L1/L2 measurements)
    cut_count_metric: int | None = None if (events.get("cuts") or {}).get("error") else len(detected_cuts)
    current_metrics_core = baseline_mod.collect_metrics(
        media=media,
        frame_count=measurements.frame_count,
        cut_count=cut_count_metric,
        loudness=measurements.loudness,
        summary=None,
        duration_sec=measurements.duration_sec,
    )
    if baseline_path:
        width = media.video.width if media.video else None
        height = media.video.height if media.video else None
        baseline_checks, baseline_info = baseline_mod.compare_baseline(
            baseline_path,
            current_video_path=resolved_video,
            current_metrics=current_metrics_core,
            thresholds=resolved_thresholds,
            tooling=resolved_tooling,
            duration_sec=measurements.duration_sec,
            spec=resolved_spec,
            detected_cuts=detected_cuts,
            width=width,
            height=height,
            reference_path=reference_path,
        )
        checks.extend(baseline_checks)
    else:
        baseline_info = {
            "compared": False,
            "path": None,
            "saved": None,
            "regressions": [],
            "segment_metrics": [],
            "notes": [],
        }

    # Layer 3: thumbnails + optional VLM shadow review
    thumbnails = (
        _generate_thumbnails(
            resolved_tooling,
            resolved_video,
            measurements.duration_sec,
            thumbnail_count,
            video_stream_index=media.video.index if media.video else None,
        )
        if enable_thumbnails
        else []
    )
    if vlm_review:
        review_segments = build_review_segments(
            resolved_spec,
            detected_cuts,
            measurements.duration_sec,
            count=config.VLM_SEGMENT_COUNT,
        )
    else:
        review_segments = []
    vlm_check, vlm_info = reconcile_vlm(
        resolved_video,
        review_segments,
        resolved_tooling,
        resolved_thresholds,
        requested=vlm_review,
        reviewer=vlm_reviewer,
    )
    if vlm_check is not None:
        checks.append(vlm_check)

    generated_at = datetime.now(UTC).isoformat(timespec="seconds")
    run = QARun(
        video_path=resolved_video,
        video_sha256=video_sha256,
        video_size_bytes=video_size_bytes,
        media=media,
        spec=resolved_spec,
        spec_info=dict(spec_info or {}),
        thresholds=resolved_thresholds,
        checks=checks,
        events=events,
        measurements=measurements,
        detected_cuts=detected_cuts,
        thumbnails=thumbnails,
        vlm=vlm_info,
        baseline=baseline_info,
        generated_at=generated_at,
        config_context=dict(config_context or {}),
    )

    if save_baseline_path:
        summary = summarize_checks(checks)
        width = media.video.width if media.video else None
        height = media.video.height if media.video else None
        segments = baseline_mod.choose_segments(
            resolved_spec,
            detected_cuts,
            measurements.duration_sec,
            max_segments=resolved_thresholds.max_metric_segments,
        )
        segment_metrics = baseline_mod.compute_segment_metrics_for_save(
            resolved_tooling,
            resolved_video,
            reference_path,
            segments,
            width=width,
            height=height,
        )
        metrics = baseline_mod.collect_metrics(
            media=media,
            frame_count=measurements.frame_count,
            cut_count=cut_count_metric,
            loudness=measurements.loudness,
            summary=summary,
            duration_sec=measurements.duration_sec,
        )
        payload = baseline_mod.build_baseline_save_payload(
            video_path=resolved_video,
            video_sha256=video_sha256,
            size_bytes=video_size_bytes,
            metrics=metrics,
            segments=segments,
            segment_metrics=segment_metrics,
            reference_path=reference_path,
            reference_sha256=reference_sha256,
            reference_size_bytes=reference_size_bytes,
        )
        saved_path = baseline_mod.write_baseline(save_baseline_path, payload)
        run.baseline = {**run.baseline, "saved": str(saved_path.resolve())}
        run.baseline.setdefault("notes", []).append(f"baseline saved to {saved_path.resolve()}")

    return run


__all__ = ["QARun", "run_qa"]
