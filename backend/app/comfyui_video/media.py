"""Local ffprobe/ffmpeg helpers for completed ComfyUI video outputs.

The heavy lifting lives in ``app.face_api.media.MediaTools`` (injectable
``CommandRunner``); this module keeps the video API's surface small so tests
can replace ``app.state.comfyui_video_media`` with a fake that writes tiny
placeholder files without invoking ffmpeg.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from ..face_api.media import MediaCommandError, MediaTools
from ..face_api.runner import CommandRunner, resolve_binary


def media_prerequisites() -> dict[str, Any]:
    """Report ffmpeg/ffprobe availability without spawning a subprocess."""

    def _available(path: str) -> bool:
        if not path:
            return False
        candidate = Path(path)
        if candidate.is_absolute() or "/" in path or "\\" in path:
            return candidate.is_file()
        return shutil.which(path) is not None

    ffmpeg = resolve_binary("ffmpeg", "TELA_FFMPEG")
    ffprobe = resolve_binary("ffprobe", "TELA_FFPROBE")
    return {
        "ffmpeg": {"available": _available(ffmpeg), "path": ffmpeg},
        "ffprobe": {"available": _available(ffprobe), "path": ffprobe},
    }


class VideoMedia:
    """Thin adapter over :class:`MediaTools` with probe + thumbnail helpers."""

    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        ffmpeg: str | None = None,
        ffprobe: str | None = None,
    ):
        self.tools = MediaTools(runner=runner, ffmpeg=ffmpeg, ffprobe=ffprobe)

    def probe(self, path: str | Path) -> dict[str, Any]:
        return self.tools.probe(path)

    def thumbnail(
        self,
        path: str | Path,
        out_path: Path,
        *,
        t_seconds: float = 0.5,
        height: int = 360,
    ) -> Path:
        return self.tools.extract_frame_png(path, t_seconds, out_path, height=height)


def parse_probe_json(raw: str) -> dict[str, Any]:
    """Small helper for tests/fixtures that store ffprobe-like JSON."""

    payload = json.loads(raw or "{}")
    return payload if isinstance(payload, dict) else {}


__all__ = ["MediaCommandError", "VideoMedia", "media_prerequisites", "parse_probe_json"]
