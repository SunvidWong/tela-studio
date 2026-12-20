"""Pluggable scene-cut detectors (PySceneDetect → ffmpeg scdet → frame diff)."""

from __future__ import annotations

import importlib.util
import statistics
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from . import ffmpeg
from .models import Thresholds


@dataclass
class CutDetectionResult:
    cuts: list[dict[str, Any]] = field(default_factory=list)
    # Near-threshold candidates (confirmed or not).  They are never reported as
    # primary detected cuts (so they never count as extra cuts or in the
    # baseline cut_count); the structure reconciliation only uses them to
    # rescue expected cuts that the primary threshold missed (issue #59).
    near_threshold: list[dict[str, Any]] = field(default_factory=list)
    detector: str = "none"
    error: str | None = None
    error_kind: str | None = None
    attempts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "detector": self.detector,
            "error": self.error,
            "error_kind": self.error_kind,
            "attempts": list(self.attempts),
            "cuts": list(self.cuts),
            "near_threshold": list(self.near_threshold),
        }


def _ssim_gray(left: bytes, right: bytes, width: int, height: int) -> float:
    """Block-wise grayscale SSIM between two equally sized raw frames.

    Pure standard library implementation (8x8 windows, stride 4) on the tiny
    64x36 thumbnails produced by :func:`ffmpeg.extract_gray_frames`; this is a
    confirmation signal, not a full-resolution quality metric.
    """

    size = width * height
    if size <= 0 or len(left) < size or len(right) < size:
        return 0.0
    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    window = min(8, width, height)
    stride = 4 if window >= 8 else 1
    total = 0.0
    count = 0
    for top in range(0, height - window + 1, stride):
        for left_x in range(0, width - window + 1, stride):
            sum_a = sum_b = sum_aa = sum_bb = sum_ab = 0.0
            samples = 0
            for row in range(top, top + window):
                offset = row * width + left_x
                for col in range(window):
                    a = left[offset + col]
                    b = right[offset + col]
                    sum_a += a
                    sum_b += b
                    sum_aa += a * a
                    sum_bb += b * b
                    sum_ab += a * b
                    samples += 1
            mean_a = sum_a / samples
            mean_b = sum_b / samples
            var_a = sum_aa / samples - mean_a * mean_a
            var_b = sum_bb / samples - mean_b * mean_b
            cov = sum_ab / samples - mean_a * mean_b
            numerator = (2.0 * mean_a * mean_b + c1) * (2.0 * cov + c2)
            denominator = (mean_a * mean_a + mean_b * mean_b + c1) * (var_a + var_b + c2)
            total += numerator / denominator if denominator else 1.0
            count += 1
    return total / count if count else 1.0


def _frame_diff_score(left: bytes, right: bytes) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    total = sum(abs(a - b) for a, b in zip(left, right, strict=True))
    return total / (len(left) * 255.0)


def _transition_metrics(
    previous: bytes, current: bytes, width: int, height: int
) -> dict[str, float]:
    return {
        "ssim_drop": round(max(0.0, 1.0 - _ssim_gray(previous, current, width, height)), 6),
        "frame_diff": round(_frame_diff_score(previous, current), 4),
    }


_CONFIRM_CONTEXT_FRAMES = 5
_CONTRAST_FLOOR = 1e-4


def _summarize_confirmation(
    transitions: list[tuple[int, dict[str, float]]], own_frame: int
) -> dict[str, Any] | None:
    """Summarise the candidate's own frame pair against its local background."""

    own = next((metrics for frame, metrics in transitions if frame == own_frame), None)
    if own is None:
        return None
    background = [
        metrics for frame, metrics in transitions if abs(frame - own_frame) > 1
    ]
    if not background:
        background = [metrics for frame, metrics in transitions if frame != own_frame]
    background_ssim = (
        round(float(statistics.median([float(item["ssim_drop"]) for item in background])), 6)
        if background
        else 0.0
    )
    background_diff = (
        round(float(statistics.median([float(item["frame_diff"]) for item in background])), 4)
        if background
        else 0.0
    )
    return {
        "ssim_drop": round(float(own["ssim_drop"]), 6),
        "frame_diff": round(float(own["frame_diff"]), 4),
        # The reported values come from this exact adjacent pair (issue #59
        # review suggestion: do not borrow a neighbouring frame's change).
        "frame_pair": [own_frame - 1, own_frame],
        "background_ssim_drop": background_ssim,
        "background_frame_diff": background_diff,
        "background_samples": len(background),
    }


def _raw_window_confirmation(
    raw: bytes,
    frame_size: int,
    frame_count: int,
    own_frame: int,
    width: int,
    height: int,
    cache: dict[int, dict[str, float]],
) -> dict[str, Any] | None:
    start = max(0, own_frame - _CONFIRM_CONTEXT_FRAMES - 1)
    end = min(frame_count - 1, own_frame + _CONFIRM_CONTEXT_FRAMES)
    transitions: list[tuple[int, dict[str, float]]] = []
    for new_frame in range(start + 1, end + 1):
        metrics = cache.get(new_frame)
        if metrics is None:
            previous = raw[(new_frame - 1) * frame_size : new_frame * frame_size]
            current = raw[new_frame * frame_size : (new_frame + 1) * frame_size]
            metrics = _transition_metrics(previous, current, width, height)
            cache[new_frame] = metrics
        transitions.append((new_frame, metrics))
    return _summarize_confirmation(transitions, own_frame)


def _confirmed_by_metrics(metrics: dict[str, Any] | None, thresholds: Thresholds) -> bool:
    """Local-contrast confirmation: an isolated cut-like change, not motion.

    Both grayscale SSIM drop and mean frame difference must clear their absolute
    floors *and* be clearly above the median of the surrounding transitions
    (ordinary panning/motion has similar high values before and after, while a
    cut is an isolated spike).
    """

    if not metrics:
        return False
    ssim_drop = float(metrics.get("ssim_drop") or 0.0)
    frame_diff = float(metrics.get("frame_diff") or 0.0)
    if ssim_drop < float(thresholds.cut_confirm_ssim_drop):
        return False
    if frame_diff < float(thresholds.cut_confirm_frame_diff):
        return False
    ratio = float(thresholds.cut_confirm_local_ratio)
    background_ssim = float(metrics.get("background_ssim_drop") or 0.0)
    background_diff = float(metrics.get("background_frame_diff") or 0.0)
    if ssim_drop < ratio * max(background_ssim, _CONTRAST_FLOOR):
        return False
    return frame_diff >= ratio * max(background_diff, _CONTRAST_FLOOR)


@runtime_checkable
class CutDetector(Protocol):
    name: str

    def available(self, tooling: ffmpeg.Tooling) -> tuple[bool, str | None]:
        ...

    def detect(
        self,
        tooling: ffmpeg.Tooling,
        path: str,
        fps: float,
        thresholds: Thresholds,
        *,
        video_stream_index: int | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        ...


class PySceneDetectDetector:
    name = "scenedetect"

    def available(self, tooling: ffmpeg.Tooling) -> tuple[bool, str | None]:
        try:
            if importlib.util.find_spec("scenedetect") is None:
                return False, "scenedetect package not installed"
        except (ImportError, ValueError):
            return False, "scenedetect package not available"
        return True, None

    def detect(
        self,
        tooling: ffmpeg.Tooling,
        path: str,
        fps: float,
        thresholds: Thresholds,
        *,
        video_stream_index: int | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        try:
            from scenedetect import ContentDetector, SceneManager, open_video

            video = open_video(path)
            manager = SceneManager()
            manager.add_detector(ContentDetector(threshold=float(thresholds.scenedetect_threshold)))
            manager.detect_scenes(video, show_progress=False)
            scene_list = manager.get_scene_list(start_in_scene=True)
        except Exception as exc:  # optional dependency; surface as structured error
            return [], f"scenedetect failed: {type(exc).__name__}: {exc}"
        cuts: list[dict[str, Any]] = []
        for start, _end in scene_list[1:]:
            frame: int | None = None
            try:
                frame = int(start.get_frames())
            except Exception:
                frame = None
            try:
                seconds = float(start.get_seconds())
            except Exception:
                seconds = float(start) if isinstance(start, (int, float)) else None
            if seconds is None:
                continue
            cuts.append(
                {
                    "time_sec": seconds,
                    "score": None,
                    "frame": frame if frame is not None else (round(seconds * fps) if fps > 0 else None),
                    "source": "pyscenedetect",
                }
            )
        return sorted(cuts, key=lambda item: item["time_sec"]), None


class FfmpegScdetDetector:
    name = "scdet"
    width = 64
    height = 36

    def available(self, tooling: ffmpeg.Tooling) -> tuple[bool, str | None]:
        if not tooling.ffmpeg_available:
            return False, "ffmpeg not found"
        if not ffmpeg.supports_filter(tooling, "scdet"):
            return False, "ffmpeg scdet filter unavailable"
        return True, None

    def detect(
        self,
        tooling: ffmpeg.Tooling,
        path: str,
        fps: float,
        thresholds: Thresholds,
        *,
        video_stream_index: int | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        primary = float(thresholds.scdet_threshold)
        low = min(primary, float(thresholds.scdet_low_threshold))
        raw_cuts, error = ffmpeg.detect_cuts_scdet(
            tooling,
            path,
            threshold=low,
            video_stream_index=video_stream_index,
        )
        cuts: list[dict[str, Any]] = []
        for cut in raw_cuts:
            cut["frame"] = round(cut["time_sec"] * fps) if fps > 0 else None
            score = cut.get("score")
            if score is None or float(score) >= primary:
                cuts.append(cut)
                continue
            if float(score) < low:
                continue
            frame = cut.get("frame")
            if frame is not None and frame <= 0:
                metrics, confirm_error = None, "candidate frame has no preceding frame"
            else:
                start_frame = (
                    max(0, int(frame) - _CONFIRM_CONTEXT_FRAMES - 1)
                    if frame is not None
                    else 0
                )
                end_frame = (
                    int(frame) + _CONFIRM_CONTEXT_FRAMES + 1
                    if frame is not None
                    else _CONFIRM_CONTEXT_FRAMES + 1
                )
                frames, confirm_error = ffmpeg.extract_gray_frames(
                    tooling,
                    path,
                    start_frame=start_frame,
                    end_frame=end_frame,
                    width=self.width,
                    height=self.height,
                    video_stream_index=video_stream_index,
                )
                if confirm_error:
                    # A confirmation command that actually failed must not be
                    # silently downgraded to an uncorroborated WARN.
                    return [], confirm_error
                elif len(frames) < 2:
                    metrics, confirm_error = None, "no frame pair decoded around candidate"
                else:
                    transitions: list[tuple[int, dict[str, float]]] = []
                    for index in range(1, len(frames)):
                        transition_metrics = _transition_metrics(
                            frames[index - 1],
                            frames[index],
                            self.width,
                            self.height,
                        )
                        transitions.append((start_frame + index, transition_metrics))
                    metrics = _summarize_confirmation(
                        transitions, int(frame) if frame is not None else 0
                    )
            if metrics is not None and _confirmed_by_metrics(metrics, thresholds):
                cut["confidence"] = "confirmed"
                cut["near_threshold"] = True
                cut["confirmation"] = metrics
                cuts.append(cut)
                continue
            near = dict(cut)
            near["confidence"] = "unconfirmed"
            near["near_threshold"] = True
            near["near_threshold_unconfirmed"] = True
            near["confirmation"] = metrics
            if confirm_error:
                near["confirmation_error"] = confirm_error
            cuts.append(near)
        return cuts, error


class FrameDiffDetector:
    name = "framediff"

    width = 64
    height = 36

    def available(self, tooling: ffmpeg.Tooling) -> tuple[bool, str | None]:
        if not tooling.ffmpeg_available:
            return False, "ffmpeg not found"
        return True, None

    def detect(
        self,
        tooling: ffmpeg.Tooling,
        path: str,
        fps: float,
        thresholds: Thresholds,
        *,
        video_stream_index: int | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        cmd = [
            str(tooling.ffmpeg),
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-i",
            path,
            *(["-map", f"0:{int(video_stream_index)}"] if video_stream_index is not None else []),
            "-vf",
            f"scale={self.width}:{self.height},format=gray",
            "-f",
            "rawvideo",
            "-",
        ]
        result = tooling.run(cmd, timeout=tooling.timeout_sec)
        frame_size = self.width * self.height
        if not result.ok:
            partial_frames = len(result.stdout_bytes) // frame_size if result.stdout_bytes else 0
            return [], ffmpeg.process_failure(result, "framediff", partial_count=partial_frames)
        if not result.stdout_bytes:
            return [], "failed: framediff returned no frame data"
        raw = result.stdout_bytes
        frame_count = len(raw) // frame_size
        if frame_count < 2:
            return [], None
        rate = fps if fps > 0 else 24.0
        threshold = float(thresholds.frame_diff_threshold)
        low_threshold = min(threshold, float(thresholds.frame_diff_low_threshold))
        cuts: list[dict[str, Any]] = []
        scores: list[float] = []
        previous = raw[0:frame_size]
        for index in range(1, frame_count):
            current = raw[index * frame_size : (index + 1) * frame_size]
            total = 0
            for left, right in zip(previous, current, strict=True):
                total += abs(left - right)
            score = total / (frame_size * 255.0)
            scores.append(score)
            previous = current
        metrics_cache: dict[int, dict[str, float]] = {}
        for index in range(1, frame_count):
            score = scores[index - 1]
            if score >= threshold:
                seconds = index / rate
                cuts.append(
                    {
                        "time_sec": seconds,
                        "score": round(score, 4),
                        "frame": index,
                        "source": "framediff",
                    }
                )
            elif score >= low_threshold:
                seconds = index / rate
                metrics = _raw_window_confirmation(
                    raw,
                    frame_size,
                    frame_count,
                    index,
                    self.width,
                    self.height,
                    metrics_cache,
                )
                if _confirmed_by_metrics(metrics, thresholds):
                    cuts.append(
                        {
                            "time_sec": seconds,
                            "score": round(score, 4),
                            "frame": index,
                            "source": "framediff",
                            "confidence": "confirmed",
                            "near_threshold": True,
                            "confirmation": metrics,
                        }
                    )
                else:
                    cuts.append(
                        {
                            "time_sec": seconds,
                            "score": round(score, 4),
                            "frame": index,
                            "source": "framediff",
                            "confidence": "unconfirmed",
                            "near_threshold": True,
                            "near_threshold_unconfirmed": True,
                            "confirmation": metrics,
                        }
                    )
        return cuts, None


_DETECTORS: dict[str, CutDetector] = {
    "scenedetect": PySceneDetectDetector(),
    "scdet": FfmpegScdetDetector(),
    "framediff": FrameDiffDetector(),
}
_AUTO_ORDER = ("scenedetect", "scdet", "framediff")


def detect_cuts(
    tooling: ffmpeg.Tooling,
    path: str,
    fps: float,
    thresholds: Thresholds,
    *,
    mode: str = "auto",
    video_stream_index: int | None = None,
) -> CutDetectionResult:
    mode = (mode or "auto").lower()
    attempts: list[str] = []
    if mode != "auto":
        if mode not in _DETECTORS:
            return CutDetectionResult(
                detector=mode,
                error=f"unknown cut detector {mode!r}; choose auto, scenedetect, scdet or framediff",
                error_kind="failed",
                attempts=attempts,
            )
        names = (mode,)
    else:
        names = _AUTO_ORDER
    attempted_failure = False
    for name in names:
        detector = _DETECTORS[name]
        available, reason = detector.available(tooling)
        attempts.append(f"{name}: {'available' if available else f'unavailable ({reason})'}")
        if not available:
            continue
        raw_cuts, error = detector.detect(
            tooling,
            path,
            fps,
            thresholds,
            video_stream_index=video_stream_index,
        )
        if error:
            kind = ffmpeg.error_kind(error) or "failed"
            attempts.append(f"{name}: {kind} ({ffmpeg.error_message(error)})")
            if kind == "failed":
                attempted_failure = True
            if mode == "auto":
                continue
            return CutDetectionResult(
                detector=name,
                error=error,
                error_kind=kind,
                attempts=attempts,
            )
        cuts: list[dict[str, Any]] = []
        near_threshold: list[dict[str, Any]] = []
        for cut in raw_cuts:
            if cut.get("near_threshold"):
                near_threshold.append(cut)
            else:
                cuts.append(cut)
        return CutDetectionResult(
            cuts=cuts,
            near_threshold=near_threshold,
            detector=name,
            attempts=attempts,
        )
    reason = "; ".join(attempts) or "no cut detector available"
    if attempted_failure:
        return CutDetectionResult(
            detector="none",
            error=f"cut detection failed: {reason}",
            error_kind="failed",
            attempts=attempts,
        )
    return CutDetectionResult(
        detector="none",
        error=f"no cut detector available: {reason}",
        error_kind="unavailable",
        attempts=attempts,
    )
