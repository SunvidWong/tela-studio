"""Shot splitting helpers: PySceneDetect cuts (or manual cuts) -> shot spans.

The CPU prototype used ``PySceneDetect ContentDetector(threshold=27)`` (which
found the one real cut in the 2-shot sample; ffmpeg ``scdet`` produced 20 false
positives on noisy H3 output).  PySceneDetect is optional in Tela's own Python
environment, so detection tries:

1. an in-process import of ``scenedetect``;
2. a configurable Python interpreter (``TELA_FACE_SWAP_PYTHON`` or
   ``TELA_FACE_SWAP_SCENEDETECT_PYTHON``; on a Windows host point it at the
   ComfyUI ``.venv`` Python which already has PySceneDetect 0.7.1);
3. otherwise treats the clip as a single shot with a warning (no false cuts).
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

from .runner import CommandResult, CommandRunner, MediaCommandError, SubprocessRunner

CUT_SCRIPT = r"""
import json, sys
from scenedetect import detect, ContentDetector
video = sys.argv[1]
threshold = float(sys.argv[2])
scenes = detect(video, ContentDetector(threshold=threshold))
cuts = []
for start, _end in scenes:
    frame = int(start.get_frames())
    if frame > 0:
        cuts.append(frame)
print(json.dumps({"cuts": cuts}))
"""

DEFAULT_CUT_THRESHOLD = 27.0


def normalize_cuts(cuts: list[int] | None, *, frame_count: int | None = None) -> list[int]:
    """Sorted, unique, positive cut frame indices (optionally bounded by frame_count)."""

    if not cuts:
        return []
    cleaned = sorted({int(item) for item in cuts if int(item) > 0})
    if frame_count is not None and frame_count > 0:
        cleaned = [item for item in cleaned if item < frame_count]
    return cleaned


def shots_from_cuts(cuts: list[int] | None, frame_count: int) -> list[dict[str, Any]]:
    """Split ``[0, frame_count)`` at ``cuts`` into shot span dicts."""

    count = int(frame_count)
    if count <= 0:
        return []
    bounds = [0, *normalize_cuts(cuts, frame_count=count), count]
    shots: list[dict[str, Any]] = []
    for index in range(len(bounds) - 1):
        start, end = bounds[index], bounds[index + 1]
        if end <= start:
            continue
        shots.append(
            {
                "index": len(shots),
                "name": f"shot_{len(shots) + 1:02d}",
                "start_frame": start,
                "end_frame": end,
                "frame_count": end - start,
            }
        )
    return shots


def _configured_python() -> str | None:
    for name in ("TELA_FACE_SWAP_SCENEDETECT_PYTHON", "TELA_FACE_SWAP_PYTHON"):
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return None


def _in_process_pyscenedetect(video_path: str, threshold: float) -> list[int] | None:
    try:
        from scenedetect import ContentDetector, detect  # type: ignore[import-not-found]
    except Exception:
        return None
    try:
        scene_list = detect(video_path, ContentDetector(threshold=threshold))
    except Exception:
        return None
    cuts: list[int] = []
    for start, _end in scene_list:
        frame = int(start.get_frames())
        if frame > 0:
            cuts.append(frame)
    return cuts


def detect_cuts(
    video_path: str,
    *,
    threshold: float = DEFAULT_CUT_THRESHOLD,
    runner: CommandRunner | None = None,
    timeout: float | None = None,
    python_exe: str | None = None,
) -> tuple[list[int], str, str | None]:
    """Return ``(cuts, method, warning)``; never raises on detector failure."""

    in_process = _in_process_pyscenedetect(video_path, threshold)
    if in_process is not None:
        return normalize_cuts(in_process), "pyscenedetect", None

    interpreter = python_exe or _configured_python() or sys.executable
    active_runner = runner or SubprocessRunner()
    budget = timeout if timeout is not None else float(os.getenv("TELA_FACE_SWAP_CUT_TIMEOUT", "120") or 120)
    try:
        result: CommandResult = active_runner.run(
            [interpreter, "-c", CUT_SCRIPT, str(video_path), str(threshold)],
            timeout=budget,
        )
    except MediaCommandError as exc:
        return [], "single_shot", f"PySceneDetect unavailable: {exc}"
    if result.returncode != 0:
        tail = (result.stderr or "").strip().splitlines()[-1:]
        detail = tail[0][:300] if tail else f"exit {result.returncode}"
        return [], "single_shot", f"PySceneDetect unavailable: {detail}"
    try:
        payload = json.loads((result.stdout or "").strip().splitlines()[-1])
        cuts = payload.get("cuts") if isinstance(payload, dict) else None
        if not isinstance(cuts, list):
            raise ValueError("missing cuts list")
        return normalize_cuts([int(item) for item in cuts]), "pyscenedetect", None
    except (ValueError, TypeError, IndexError) as exc:
        return [], "single_shot", f"PySceneDetect output invalid: {exc}"


__all__ = [
    "DEFAULT_CUT_THRESHOLD",
    "detect_cuts",
    "normalize_cuts",
    "shots_from_cuts",
]
