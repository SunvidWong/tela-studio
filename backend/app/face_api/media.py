"""Local media tooling for the video face swap pipeline (ffmpeg/ffprobe based).

Everything that shells out is injectable through :class:`CommandRunner` so
tests can drive the pipeline without ffmpeg or PySceneDetect installed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from .runner import CommandResult, CommandRunner, MediaCommandError, SubprocessRunner, resolve_binary

_PSNR_AVERAGE = re.compile(r"average:([0-9.]+|inf)")
_QA_SCRIPT = Path(__file__).resolve().parent / "worker" / "qa_video.py"
_IDENTITY_SCRIPT = Path(__file__).resolve().parent / "worker" / "identity_score.py"
_QA_IDENTITY_SCRIPT = Path(__file__).resolve().parent / "worker" / "qa_identity.py"


def _fraction_to_float(raw: Any) -> float:
    text = str(raw or "").strip()
    if not text:
        return 0.0
    if "/" in text:
        numerator, _, denominator = text.partition("/")
        try:
            den = float(denominator)
            return float(numerator) / den if den else 0.0
        except ValueError:
            return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def parse_probe(payload: Any) -> dict[str, Any]:
    """Normalize ``ffprobe -print_format json -show_streams -show_format`` output."""

    data = payload if isinstance(payload, dict) else {}
    streams = data.get("streams") if isinstance(data.get("streams"), list) else []
    fmt = data.get("format") if isinstance(data.get("format"), dict) else {}
    video = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), {})
    fps = _fraction_to_float(video.get("avg_frame_rate")) or _fraction_to_float(video.get("r_frame_rate"))

    def _duration_ms(*raw_values: Any) -> float | None:
        for raw in raw_values:
            if raw is None or raw == "":
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if value > 0:
                return round(value * 1000, 1)
        return None

    duration_raw = fmt.get("duration") or video.get("duration") or 0
    try:
        duration = float(duration_raw)
    except (TypeError, ValueError):
        duration = 0.0
    audio_duration_ms = _duration_ms(audio.get("duration"), fmt.get("duration")) if audio else None
    frame_count = 0
    try:
        raw_frames = int(str(video.get("nb_frames") or "0").strip())
        frame_count = max(0, raw_frames)
    except ValueError:
        frame_count = 0
    if frame_count <= 0 and duration > 0 and fps > 0:
        frame_count = max(0, round(duration * fps))
    return {
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "fps": round(fps, 6),
        "frame_count": frame_count,
        "duration_ms": round(duration * 1000, 1),
        "video_duration_ms": _duration_ms(video.get("duration"), fmt.get("duration")),
        "audio_duration_ms": audio_duration_ms,
        "has_audio": bool(audio),
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name"),
        "audio_channels": audio.get("channels"),
        "audio_sample_rate": audio.get("sample_rate"),
    }


def parse_psnr(stderr: str) -> float | None:
    """Extract the ``average`` PSNR from ffmpeg's ``psnr`` filter output."""

    match = _PSNR_AVERAGE.search(stderr or "")
    if not match:
        return None
    raw = match.group(1)
    if raw == "inf":
        return float("inf")
    try:
        return float(raw)
    except ValueError:
        return None


def helper_python() -> str | None:
    for name in ("TELA_FACE_SWAP_QA_PYTHON", "TELA_FACE_SWAP_SCENEDETECT_PYTHON", "TELA_FACE_SWAP_PYTHON"):
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return None


def _binary_available(path: str) -> bool:
    if not path:
        return False
    if os.path.isabs(path) or os.sep in path or (os.altsep and os.altsep in path):
        return Path(path).is_file()
    return shutil.which(path) is not None


def local_prerequisites() -> dict[str, Any]:
    """Report local tool availability for the status endpoint (no subprocess)."""

    ffmpeg = resolve_binary("ffmpeg", "TELA_FFMPEG")
    ffprobe = resolve_binary("ffprobe", "TELA_FFPROBE")
    python = helper_python()
    return {
        "ffmpeg": {"available": _binary_available(ffmpeg), "path": ffmpeg},
        "ffprobe": {"available": _binary_available(ffprobe), "path": ffprobe},
        "helper_python": {
            "configured": bool(python),
            "path": python,
            "exists": _binary_available(python) if python else False,
            "env": "TELA_FACE_SWAP_PYTHON",
        },
        "face_qa_script": {"available": _QA_SCRIPT.is_file(), "path": str(_QA_SCRIPT)},
        "identity_score_script": {"available": _IDENTITY_SCRIPT.is_file(), "path": str(_IDENTITY_SCRIPT)},
        "qa_identity_script": {"available": _QA_IDENTITY_SCRIPT.is_file(), "path": str(_QA_IDENTITY_SCRIPT)},
        "identity_models": {
            "arcface_env": "TELA_FACE_SWAP_IDENTITY_ARCFACE_PATH",
            "arcface_configured": bool((os.getenv("TELA_FACE_SWAP_IDENTITY_ARCFACE_PATH") or "").strip()),
            "yunet_env": "TELA_FACE_SWAP_IDENTITY_YUNET_PATH",
            "yunet_configured": bool((os.getenv("TELA_FACE_SWAP_IDENTITY_YUNET_PATH") or "").strip()),
            "model_dir_env": "TELA_FACE_SWAP_QA_MODEL_DIR",
            "model_dir_configured": bool((os.getenv("TELA_FACE_SWAP_QA_MODEL_DIR") or "").strip()),
        },
    }


def _tail(text: str, limit: int = 400) -> str:
    lines = [line for line in (text or "").strip().splitlines() if line.strip()]
    return (lines[-1] if lines else "")[:limit]


class MediaTools:
    """ffmpeg/ffprobe operations used by the face swap pipeline."""

    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        ffmpeg: str | None = None,
        ffprobe: str | None = None,
    ):
        self.runner = runner or SubprocessRunner()
        self.ffmpeg = ffmpeg or resolve_binary("ffmpeg", "TELA_FFMPEG")
        self.ffprobe = ffprobe or resolve_binary("ffprobe", "TELA_FFPROBE")

    def _run(self, argv: list[str], *, timeout: float = 120.0) -> CommandResult:
        result = self.runner.run(argv, timeout=timeout)
        if result.returncode != 0:
            raise MediaCommandError(f"{Path(argv[0]).name} failed ({result.returncode}): {_tail(result.stderr)}")
        return result

    def probe(self, path: str | Path) -> dict[str, Any]:
        result = self._run(
            [
                self.ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_streams",
                "-show_format",
                str(path),
            ],
            timeout=60,
        )
        try:
            payload = json.loads(result.stdout or "{}")
        except ValueError as exc:
            raise MediaCommandError(f"ffprobe returned invalid JSON for {path}: {exc}") from exc
        info = parse_probe(payload)
        if info["width"] <= 0 or info["height"] <= 0:
            raise MediaCommandError(f"ffprobe found no video stream in {path}")
        return info

    def ensure_audio(self, source_path: str | Path, workdir: Path, probe: dict[str, Any]) -> str:
        """Return a source with an audio track; add a silent AAC track when missing."""

        if probe.get("has_audio"):
            return str(source_path)
        target = workdir / "source_with_silence.mp4"
        self._run(
            [
                self.ffmpeg,
                "-y",
                "-v",
                "error",
                "-i",
                str(source_path),
                "-f",
                "lavfi",
                "-i",
                "anullsrc=channel_layout=stereo:sample_rate=48000",
                "-shortest",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                str(target),
            ],
            timeout=600,
        )
        return str(target)

    def assemble(
        self,
        shot_paths: list[str | Path],
        source_path: str | Path,
        out_path: str | Path,
        workdir: Path,
        *,
        has_audio: bool,
        source_audio_codec: str | None = None,
        max_frames: int | None = None,
    ) -> Path:
        """Concatenate per-shot videos (mp4 intermediate) and mux original audio.

        The intermediate used to be Matroska (``assembled.mkv``), whose 1 ms
        timestamp resolution quantised 24 fps frames to 0/42/83/125 ms; the
        final mp4 then reported ``avg_frame_rate=17500/729`` (~24.0055) instead
        of 24/1.  Shot outputs are already H.264/MP4, so concatenating into an
        mp4 intermediate keeps the exact 1/12288 time base.  The final mux also
        no longer passes ``-shortest``: the source audio track is often slightly
        longer than the video (e.g. 4.450 s vs 4.375 s) and ``-shortest`` used
        to drop its last ~0.1 s.  Copying the full source audio keeps the
        original length while the video stream stays bit-for-bit unchanged.
        """

        if not shot_paths:
            raise MediaCommandError("no shot videos to assemble")
        if len(shot_paths) == 1:
            video_input = Path(shot_paths[0])
        else:
            list_path = workdir / "concat.txt"
            lines = []
            for item in shot_paths:
                posix = Path(item).resolve().as_posix().replace("'", "'\\''")
                lines.append(f"file '{posix}'")
            list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            video_input = workdir / "assembled.mp4"
            self._run(
                [
                    self.ffmpeg,
                    "-y",
                    "-v",
                    "error",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(list_path),
                    "-c",
                    "copy",
                    "-an",
                    str(video_input),
                ],
                timeout=600,
            )
        if max_frames is not None and int(max_frames) > 0:
            # Trim video-only first with stream copy; applying -frames:v on the
            # final mux would also stop the audio stream early (e.g. 107->105
            # frames cut audio 4450ms -> 4352ms).  The final mux below then
            # keeps the full source audio track.
            trimmed = workdir / f"{Path(out_path).stem}_trimmed.mp4"
            self._run(
                [
                    self.ffmpeg,
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(video_input),
                    "-map",
                    "0:v:0",
                    "-c:v",
                    "copy",
                    "-an",
                    "-frames:v",
                    str(int(max_frames)),
                    str(trimmed),
                ],
                timeout=600,
            )
            video_input = trimmed
        out = Path(out_path)
        argv = [
            self.ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(video_input),
        ]
        if has_audio:
            argv += ["-i", str(source_path)]
            copy_audio = str(source_audio_codec or "").lower() in ("aac", "mp3")
            argv += [
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "copy",
                "-c:a",
                "copy" if copy_audio else "aac",
            ]
            if not copy_audio:
                argv += ["-b:a", "192k"]
        else:
            argv += ["-map", "0:v:0", "-c:v", "copy", "-an"]
        argv += ["-movflags", "+faststart", str(out)]
        self._run(argv, timeout=600)
        return out

    def extract_frame_png(self, path: str | Path, t_seconds: float, out_png: Path, *, height: int = 360) -> Path:
        out_png.parent.mkdir(parents=True, exist_ok=True)
        self._run(
            [
                self.ffmpeg,
                "-y",
                "-v",
                "error",
                "-ss",
                f"{max(t_seconds, 0.0):.3f}",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-vf",
                f"scale=-2:{height}",
                str(out_png),
            ],
            timeout=120,
        )
        return out_png

    def stack_pair(self, source_png: Path, output_png: Path, pair_png: Path) -> Path:
        self._run(
            [
                self.ffmpeg,
                "-y",
                "-v",
                "error",
                "-i",
                str(source_png),
                "-i",
                str(output_png),
                "-filter_complex",
                "hstack=inputs=2",
                str(pair_png),
            ],
            timeout=120,
        )
        return pair_png

    def measure_psnr(self, source_path: str | Path, output_path: str | Path, t_seconds: float) -> float | None:
        argv = [
            self.ffmpeg,
            "-v",
            "info",
            "-nostats",
            "-ss",
            f"{max(t_seconds, 0.0):.3f}",
            "-i",
            str(source_path),
            "-ss",
            f"{max(t_seconds, 0.0):.3f}",
            "-i",
            str(output_path),
            "-filter_complex",
            "[0:v][1:v]psnr",
            "-frames:v",
            "1",
            "-f",
            "null",
            "-",
        ]
        result = self.runner.run(argv, timeout=180)
        if result.returncode != 0:
            return None
        return parse_psnr(result.stderr or result.stdout or "")

    def run_face_qa(
        self,
        source_path: str | Path,
        output_path: str | Path,
        *,
        picks: list[int],
        timeout: float | None = None,
        python_exe: str | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Run the optional OpenCV/YOLO QA helper; returns ``(payload, reason)``."""

        if not _QA_SCRIPT.is_file():
            return None, "qa helper script missing"
        interpreter = python_exe or helper_python()
        if not interpreter:
            return None, "face QA helper not configured (set TELA_FACE_SWAP_PYTHON to a Python with cv2+numpy+ultralytics)"
        argv = [
            interpreter,
            str(_QA_SCRIPT),
            "--src",
            str(source_path),
            "--out",
            str(output_path),
            "--picks",
            ",".join(str(item) for item in picks),
        ]
        detector = (os.getenv("TELA_FACE_SWAP_DETECTOR_PATH") or "").strip()
        if detector:
            argv += ["--detector", detector]
        budget = timeout if timeout is not None else float(os.getenv("TELA_FACE_SWAP_QA_TIMEOUT", "600") or 600)
        try:
            result = self.runner.run(argv, timeout=budget)
        except MediaCommandError as exc:
            return None, f"face QA helper failed: {exc}"
        if result.returncode != 0:
            return None, f"face QA helper exit {result.returncode}: {_tail(result.stderr)}"
        lines = [line for line in (result.stdout or "").strip().splitlines() if line.strip()]
        if not lines:
            return None, "face QA helper produced no output"
        try:
            payload = json.loads(lines[-1])
        except ValueError as exc:
            return None, f"face QA helper returned invalid JSON: {exc}"
        return (payload if isinstance(payload, dict) else None), None

    def score_identity(
        self,
        reference_path: str | Path,
        output_path: str | Path,
        *,
        picks: list[int],
        identity_model: str = "clip_vision",
        timeout: float | None = None,
        python_exe: str | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Score output-vs-reference face identity with CLIP vision (optional).

        Returns ``(payload, None)`` when the helper produced a score, or
        ``(None, reason)`` when scoring is skipped/unavailable (missing Python
        env, ComfyUI clip_vision loader, model weights, detector or no face in
        the sampled frames).  Never raises for expected environment gaps.
        """

        if not _IDENTITY_SCRIPT.is_file():
            return None, "identity score helper script missing"
        interpreter = python_exe or helper_python()
        if not interpreter:
            return None, (
                "identity scoring not configured (set TELA_FACE_SWAP_PYTHON to a Python with "
                "cv2+numpy+torch and ComfyUI's clip_vision models)"
            )
        ref = Path(reference_path)
        if not ref.is_file():
            return None, f"reference face image missing: {ref.name}"
        out = Path(output_path)
        if not out.is_file():
            return None, f"output video missing: {out.name}"
        argv = [
            interpreter,
            str(_IDENTITY_SCRIPT),
            "--reference",
            str(ref),
            "--output",
            str(out),
            "--picks",
            ",".join(str(item) for item in picks),
            "--model",
            str(identity_model or "clip_vision"),
        ]
        detector = (os.getenv("TELA_FACE_SWAP_DETECTOR_PATH") or "").strip()
        if detector:
            argv += ["--detector", detector]
        model_path = (os.getenv("TELA_FACE_SWAP_CLIP_VISION_PATH") or "").strip()
        if model_path:
            argv += ["--model-path", model_path]
        comfyui_root = (os.getenv("TELA_FACE_SWAP_COMFYUI_ROOT") or "").strip()
        if comfyui_root:
            argv += ["--comfyui-root", comfyui_root]
        device = (os.getenv("TELA_FACE_SWAP_IDENTITY_DEVICE") or "").strip()
        if device:
            argv += ["--device", device]
        budget = timeout
        if budget is None:
            raw_timeout = (
                os.getenv("TELA_FACE_SWAP_IDENTITY_TIMEOUT")
                or os.getenv("TELA_FACE_SWAP_QA_TIMEOUT")
                or "600"
            )
            try:
                budget = float(raw_timeout)
            except ValueError:
                budget = 600.0
        try:
            result = self.runner.run(argv, timeout=budget)
        except MediaCommandError as exc:
            return None, f"identity score helper failed: {exc}"
        if result.returncode != 0:
            return None, f"identity score helper exit {result.returncode}: {_tail(result.stderr)}"
        lines = [line for line in (result.stdout or "").strip().splitlines() if line.strip()]
        if not lines:
            return None, "identity score helper produced no output"
        try:
            payload = json.loads(lines[-1])
        except ValueError as exc:
            return None, f"identity score helper returned invalid JSON: {exc}"
        if not isinstance(payload, dict):
            return None, "identity score helper returned a non-object payload"
        if payload.get("available") is False:
            return None, str(payload.get("reason") or "identity scoring skipped")
        score = payload.get("identity_score")
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            return None, "identity score helper returned no numeric identity_score"
        return payload, None

    def score_identity_arcface(
        self,
        reference_path: str | Path,
        source_path: str | Path,
        output_path: str | Path,
        *,
        timeout: float | None = None,
        python_exe: str | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Run the ArcFace identity / contrast / source-SSIM helper (character_swap QA).

        Returns ``(payload, None)`` when the helper produced a JSON object
        (``available`` true or false) and ``(None, reason)`` when the helper is
        missing, not configured, crashed or printed invalid JSON.  Model weights
        are never bundled with the repo: point the helper at them via
        ``TELA_FACE_SWAP_QA_MODEL_DIR`` or the per-file env vars.
        """

        if not _QA_IDENTITY_SCRIPT.is_file():
            return None, "identity QA helper script missing"
        interpreter = python_exe or helper_python()
        if not interpreter:
            return None, (
                "identity QA helper not configured (set TELA_FACE_SWAP_PYTHON to a Python with "
                "cv2+numpy+onnxruntime)"
            )
        ref = Path(reference_path)
        if not ref.is_file():
            return None, f"reference face image missing: {ref.name}"
        out = Path(output_path)
        if not out.is_file():
            return None, f"output video missing: {out.name}"
        argv = [
            interpreter,
            str(_QA_IDENTITY_SCRIPT),
            "--reference",
            str(ref),
            "--output",
            str(out),
        ]
        if source_path:
            argv += ["--source", str(source_path)]
        arcface = (os.getenv("TELA_FACE_SWAP_IDENTITY_ARCFACE_PATH") or "").strip()
        if arcface:
            argv += ["--arcface-model", arcface]
        yunet = (os.getenv("TELA_FACE_SWAP_IDENTITY_YUNET_PATH") or "").strip()
        if yunet:
            argv += ["--yunet-model", yunet]
        model_dir = (os.getenv("TELA_FACE_SWAP_QA_MODEL_DIR") or "").strip()
        if model_dir:
            argv += ["--model-dir", model_dir]
        source_ssim_max = (os.getenv("TELA_FACE_SWAP_QA_SOURCE_SIMILARITY_MAX") or "").strip()
        if source_ssim_max:
            argv += ["--source-ssim-max", source_ssim_max]
        budget = timeout
        if budget is None:
            raw_timeout = (
                os.getenv("TELA_FACE_SWAP_IDENTITY_TIMEOUT")
                or os.getenv("TELA_FACE_SWAP_QA_TIMEOUT")
                or "600"
            )
            try:
                budget = float(raw_timeout)
            except ValueError:
                budget = 600.0
        try:
            result = self.runner.run(argv, timeout=budget)
        except MediaCommandError as exc:
            return None, f"identity QA helper failed: {exc}"
        if result.returncode != 0:
            return None, f"identity QA helper exit {result.returncode}: {_tail(result.stderr)}"
        lines = [line for line in (result.stdout or "").strip().splitlines() if line.strip()]
        if not lines:
            return None, "identity QA helper produced no output"
        try:
            payload = json.loads(lines[-1])
        except ValueError as exc:
            return None, f"identity QA helper returned invalid JSON: {exc}"
        if not isinstance(payload, dict):
            return None, "identity QA helper returned a non-object payload"
        return payload, None


__all__ = [
    "MediaCommandError",
    "MediaTools",
    "helper_python",
    "local_prerequisites",
    "parse_probe",
    "parse_psnr",
]
