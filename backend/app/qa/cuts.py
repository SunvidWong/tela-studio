"""Pluggable scene-cut detectors (PySceneDetect → ffmpeg scdet → frame diff)."""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from . import ffmpeg
from .models import Thresholds


@dataclass
class CutDetectionResult:
    cuts: list[dict[str, Any]] = field(default_factory=list)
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
        }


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
        cuts, error = ffmpeg.detect_cuts_scdet(
            tooling,
            path,
            threshold=thresholds.scdet_threshold,
            video_stream_index=video_stream_index,
        )
        for cut in cuts:
            cut["frame"] = round(cut["time_sec"] * fps) if fps > 0 else None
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
        cuts: list[dict[str, Any]] = []
        previous = raw[0:frame_size]
        for index in range(1, frame_count):
            current = raw[index * frame_size : (index + 1) * frame_size]
            total = 0
            for left, right in zip(previous, current, strict=True):
                total += abs(left - right)
            score = total / (frame_size * 255.0)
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
            previous = current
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
        cuts, error = detector.detect(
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
        return CutDetectionResult(cuts=cuts, detector=name, attempts=attempts)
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
