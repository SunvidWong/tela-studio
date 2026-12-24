"""Safe ffmpeg / ffprobe execution for Delivery (plan v4.7 modules 9/10).

Design rules (plan §4 edit/assemble + §15 operations/security):

* **List argv only** — never ``shell=True``.  Every command is a ``list[str]``.
* **Binary discovery order**: ``TELA_FFMPEG`` / ``TELA_FFPROBE`` env vars →
  ``<data_root>/tools/ffmpeg/bin/ffmpeg.exe`` (the documented
  ``<TELA_WORKBENCH_ROOT>/tools/ffmpeg/bin`` location) → ``PATH``.  When nothing is
  found the runner reports ``available=False`` and callers return a structured
  "unavailable" status instead of pretending the render succeeded.
* **Timeout + capture** — stdout/stderr captured and truncated; timeout or a
  cancellation event kills the child process.
* **Env injection** — child processes get the core C:-guard environment
  (:func:`app.core.guards.build_env`) so TMP/TEMP/HF_HOME/... stay inside
  ``data_root`` and nothing is written to ``C:``.
* **Path sandbox** — every input/output path handed to ffmpeg must resolve
  inside ``data_root``.  ``..`` segments, UNC paths (``\\\\host\\share``) and
  symlinks pointing outside the root are rejected with a structured error.

Tests can inject a fake runner via ``app.state.ffmpeg_runner`` (any object with
``available``, ``run(argv)`` and ``probe(path)``) or instantiate
:class:`FfmpegRunner` with explicit binaries.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.errors import Error
from ..core.guards import build_env

FFMPEG_ENV = "TELA_FFMPEG"
FFPROBE_ENV = "TELA_FFPROBE"
WINDOWS_FFMPEG_RELATIVE = ("tools", "ffmpeg", "bin")
WINDOWS_LEGACY_TOOLS = str(
    Path(os.getenv("TELA_WORKBENCH_ROOT", str(Path.home() / "TelaStudio")))
    / "tools"
    / "ffmpeg"
    / "bin"
)

_STDERR_TAIL = 2000
_UNSAFE_ARG_RE = re.compile(r"^(\\\\|//)")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_FILTER_PATH_RE = re.compile(
    r"(?:ass|subtitles|movie|amovie)=('|\")([^'\"]+)\1|(?:ass|subtitles|movie|amovie)=([^:,\[\]]+)"
)
_FILTER_OPTION_PATH_RE = re.compile(
    r"(?:^|[:=])(?:file|input|result)=(?:'((?:\\.|[^'])+)'|\"((?:\\.|[^\"])+)\"|((?:\\.|[^:,\[\]])+))"
)


class FfmpegUnavailable(RuntimeError):
    """The ffmpeg/ffprobe binary could not be located."""

    def __init__(self, binary: str, searched: Sequence[str] | None = None, detail: str | None = None):
        super().__init__(detail or f"{binary} not found")
        self.binary = binary
        self.searched = list(searched or [])
        self.detail = detail


class PathPolicyError(ValueError):
    """A path is outside the data_root sandbox or uses a rejected form."""

    def __init__(self, path: Any, reason: str):
        super().__init__(f"{reason}: {path}")
        self.path = str(path)
        self.reason = reason


@dataclass(frozen=True)
class RunResult:
    ok: bool
    command: tuple[str, ...]
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    cancelled: bool = False
    duration_sec: float = 0.0
    error: str | None = None

    @property
    def stdout_tail(self) -> str:
        return _tail(self.stdout)

    @property
    def stderr_tail(self) -> str:
        return _tail(self.stderr)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "command": list(self.command),
            "returncode": self.returncode,
            "stdout_tail": self.stdout_tail,
            "stderr_tail": self.stderr_tail,
            "timed_out": self.timed_out,
            "cancelled": self.cancelled,
            "duration_sec": round(self.duration_sec, 3),
            "error": self.error,
        }


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    path: str
    error: str | None = None
    format_name: str | None = None
    duration_sec: float | None = None
    size_bytes: int | None = None
    bit_rate: int | None = None
    has_video: bool = False
    has_audio: bool = False
    video: dict[str, Any] = field(default_factory=dict)
    audio: dict[str, Any] = field(default_factory=dict)
    stream_count: int = 0

    @property
    def frame_count(self) -> int | None:
        value = self.video.get("frame_count") if self.video else None
        return int(value) if value is not None else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "path": self.path,
            "error": self.error,
            "format_name": self.format_name,
            "duration_sec": self.duration_sec,
            "size_bytes": self.size_bytes,
            "bit_rate": self.bit_rate,
            "has_video": self.has_video,
            "has_audio": self.has_audio,
            "frame_count": self.frame_count,
            "video": dict(self.video),
            "audio": dict(self.audio),
            "stream_count": self.stream_count,
        }


def _tail(text: str | None, limit: int = _STDERR_TAIL) -> str:
    if not text:
        return ""
    cleaned = text.strip()
    return cleaned[-limit:]


def _fraction(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value)
    try:
        if "/" in text:
            num, den = text.split("/", 1)
            denominator = float(den)
            if denominator == 0:
                return None
            return float(num) / denominator
        return float(text)
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


class PathSandbox:
    """Restrict ffmpeg inputs/outputs to the configured data_root."""

    def __init__(self, roots: Iterable[str | os.PathLike[str]]):
        self.roots = tuple(Path(root).expanduser().resolve() for root in roots)
        if not self.roots:
            raise ValueError("PathSandbox requires at least one root")

    def check(self, path: Any, *, label: str = "path", must_exist: bool | None = None) -> Path:
        if path is None or str(path).strip() == "":
            raise PathPolicyError(path, f"{label} is empty")
        raw = str(path)
        if "\x00" in raw:
            raise PathPolicyError(raw, f"{label} contains NUL")
        if _UNSAFE_ARG_RE.match(raw):
            raise PathPolicyError(raw, f"{label} is a UNC/network path")
        if raw.startswith("~"):
            raise PathPolicyError(raw, f"{label} must be an absolute path")
        parts = re.split(r"[\\/]+", raw)
        if ".." in parts:
            raise PathPolicyError(raw, f"{label} contains '..'")
        candidate = Path(raw)
        if _DRIVE_RE.match(raw) and os.name != "nt":
            raise PathPolicyError(raw, f"{label} is a Windows drive path outside this host")
        if not candidate.is_absolute():
            # Relative paths resolve against the first root, never the process cwd.
            candidate = self.roots[0] / candidate
        try:
            resolved = candidate.resolve()
        except OSError as exc:  # pragma: no cover - unreadable symlink loop
            raise PathPolicyError(raw, f"{label} cannot be resolved: {exc}") from exc
        if not any(
            resolved == root or resolved.is_relative_to(root) for root in self.roots
        ):
            raise PathPolicyError(raw, f"{label} escapes data_root")
        if must_exist is True and not resolved.is_file():
            raise PathPolicyError(raw, f"{label} does not exist")
        return resolved

    def resolve(self, path: Any, *, label: str = "path") -> Path:
        return self.check(path, label=label)


def _candidate_from_env(env: dict[str, str], name: str) -> tuple[str | None, str | None]:
    raw = env.get(name)
    if not raw:
        return None, None
    text = raw.strip().strip('"').strip("'")
    if not text:
        return None, None
    candidate = Path(text).expanduser()
    if candidate.is_file():
        return str(candidate), None
    which = shutil.which(text)
    if which:
        return which, None
    return None, f"{name}={text!r} does not exist"


def _discover(
    name: str,
    env: dict[str, str],
    *,
    explicit: str | None = None,
    data_root: str | os.PathLike[str] | None = None,
) -> tuple[str | None, list[str]]:
    """Return (binary path, searched locations) following the documented order."""

    searched: list[str] = []
    if explicit:
        searched.append(explicit)
        if Path(explicit).expanduser().is_file():
            return str(Path(explicit).expanduser()), searched
        which = shutil.which(explicit)
        if which:
            return which, searched
    env_name = FFMPEG_ENV if name == "ffmpeg" else FFPROBE_ENV
    found, _problem = _candidate_from_env(env, env_name)
    searched.append(f"env:{env_name}")
    if found:
        return found, searched
    suffixes = (".exe", "") if os.name == "nt" else ("", ".exe")
    bin_dirs: list[Path] = []
    if data_root is not None:
        bin_dirs.append(Path(data_root).joinpath(*WINDOWS_FFMPEG_RELATIVE))
    legacy = Path(WINDOWS_LEGACY_TOOLS)
    if os.name == "nt" and legacy not in bin_dirs:
        bin_dirs.append(legacy)
    for directory in bin_dirs:
        for suffix in suffixes:
            candidate = directory / f"{name}{suffix}"
            searched.append(str(candidate))
            try:
                if candidate.is_file():
                    return str(candidate), searched
            except OSError:  # pragma: no cover - unreadable drive
                continue
    which = shutil.which(name)
    searched.append(f"PATH:{name}")
    if which:
        return which, searched
    return None, searched


class FfmpegRunner:
    """Run ffmpeg/ffprobe with sandboxed paths and captured output."""

    def __init__(
        self,
        data_root: str | os.PathLike[str],
        *,
        ffmpeg: str | None = None,
        ffprobe: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int = 900,
        cwd: str | os.PathLike[str] | None = None,
        sandbox_roots: Sequence[str] | None = None,
    ):
        self.data_root = Path(data_root).expanduser().resolve()
        self._base_env = dict(os.environ if env is None else env)
        self._explicit_ffmpeg = ffmpeg
        self._explicit_ffprobe = ffprobe
        self.timeout = int(timeout)
        self._cwd = Path(cwd).expanduser().resolve() if cwd is not None else None
        roots = list(sandbox_roots) if sandbox_roots else [str(self.data_root)]
        self.sandbox = PathSandbox(roots)
        self.ffmpeg_path, self.ffmpeg_searched = _discover(
            "ffmpeg", self._base_env, explicit=ffmpeg, data_root=self.data_root
        )
        self.ffprobe_path, self.ffprobe_searched = _discover(
            "ffprobe", self._base_env, explicit=ffprobe, data_root=self.data_root
        )
        self._env_cache: dict[str, str] | None = None
        self._capabilities: dict[str, Any] | None = None

    # -- discovery / capabilities ---------------------------------------

    @property
    def available(self) -> bool:
        return bool(self.ffmpeg_path)

    @property
    def ffprobe_available(self) -> bool:
        return bool(self.ffprobe_path)

    def diagnostics(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "ffprobe_available": self.ffprobe_available,
            "ffmpeg": self.ffmpeg_path,
            "ffprobe": self.ffprobe_path,
            "ffmpeg_searched": list(self.ffmpeg_searched),
            "ffprobe_searched": list(self.ffprobe_searched),
            "data_root": str(self.data_root),
        }

    def environment(self) -> dict[str, str]:
        if self._env_cache is None:
            try:
                self._env_cache = build_env(self.data_root, base=self._base_env)
            except (ValueError, OSError):  # pragma: no cover - defensive
                self._env_cache = dict(self._base_env)
        return dict(self._env_cache)

    def working_dir(self) -> Path:
        if self._cwd is not None:
            self._cwd.mkdir(parents=True, exist_ok=True)
            return self._cwd
        tmp = Path(self.environment().get("TMP", str(self.data_root / "tmp")))
        tmp.mkdir(parents=True, exist_ok=True)
        return self.sandbox.check(tmp, label="cwd")

    def capabilities(self) -> dict[str, Any]:
        """Probe available filters/encoders once (used for burn-in decisions)."""

        if self._capabilities is not None:
            return dict(self._capabilities)
        info: dict[str, Any] = {
            "available": self.available,
            "ffmpeg": self.ffmpeg_path,
            "ffprobe": self.ffprobe_path,
            "version": None,
            "filters": [],
            "encoders": [],
            "filters_known": False,
            "encoders_known": False,
            "has_ass": False,
            "has_loudnorm": False,
            "has_sidechaincompress": False,
            "has_vidstab": False,
            "has_lut3d": False,
            "has_libx264": False,
            "has_aac": False,
            "has_pcm_s16le": False,
        }
        if not self.available:
            self._capabilities = info
            return dict(info)
        version = self._run_raw([self.ffmpeg_path, "-hide_banner", "-version"], timeout=30)
        if version.ok:
            first = (version.stdout or "").splitlines()
            info["version"] = first[0].strip() if first else None
        filters = self._run_raw(
            [self.ffmpeg_path, "-hide_banner", "-filters"], timeout=60
        )
        if filters.ok:
            names = _parse_filter_names(filters.stdout)
            info["filters"] = sorted(names)
            info["filters_known"] = True
            info["has_ass"] = "ass" in names
            info["has_loudnorm"] = "loudnorm" in names
            info["has_sidechaincompress"] = "sidechaincompress" in names
            info["has_vidstab"] = (
                "vidstabdetect" in names and "vidstabtransform" in names
            )
            info["has_lut3d"] = "lut3d" in names
        encoders = self._run_raw(
            [self.ffmpeg_path, "-hide_banner", "-encoders"], timeout=60
        )
        if encoders.ok:
            names = _parse_encoder_names(encoders.stdout)
            info["encoders"] = sorted(names)
            info["encoders_known"] = True
            info["has_libx264"] = "libx264" in names
            info["has_aac"] = "aac" in names
            info["has_pcm_s16le"] = "pcm_s16le" in names
        self._capabilities = info
        return dict(info)

    def supports_filter(self, name: str) -> bool:
        info = self.capabilities()
        return bool(info.get("filters_known") and name in set(info.get("filters") or ()))

    # -- execution -------------------------------------------------------

    def _run_raw(
        self,
        argv: Sequence[str],
        *,
        timeout: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RunResult:
        command = [str(part) for part in argv]
        started = time.monotonic()
        limit = self.timeout if timeout is None else int(timeout)
        try:
            proc = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf8",
                errors="replace",
                env=self.environment(),
                cwd=str(self.working_dir()),
            )
        except OSError as exc:
            return RunResult(
                ok=False,
                command=tuple(command),
                returncode=None,
                error=f"failed to start ffmpeg: {exc}",
                duration_sec=time.monotonic() - started,
            )
        stdout = ""
        stderr = ""
        timed_out = False
        cancelled = False
        deadline = started + limit
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    proc.kill()
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    proc.kill()
                    break
                try:
                    stdout, stderr = proc.communicate(timeout=min(0.25, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if timed_out or cancelled:
                try:
                    stdout, stderr = proc.communicate(timeout=10)
                except subprocess.TimeoutExpired:  # pragma: no cover - stubborn child
                    proc.kill()
                    stdout, stderr = "", ""
        finally:
            if proc.poll() is None:  # pragma: no cover - defensive
                proc.kill()
        elapsed = time.monotonic() - started
        code = proc.returncode
        if timed_out:
            error = f"ffmpeg timed out after {limit}s"
        elif cancelled:
            error = "ffmpeg cancelled"
        elif code != 0:
            error = f"ffmpeg exited {code}: {_tail(stderr or stdout)}"
        else:
            error = None
        return RunResult(
            ok=error is None,
            command=tuple(command),
            returncode=code,
            stdout=stdout or "",
            stderr=stderr or "",
            timed_out=timed_out,
            cancelled=cancelled,
            duration_sec=elapsed,
            error=error,
        )

    def _binary_for(self, argv: Sequence[str]) -> list[str]:
        command = [str(part) for part in argv]
        if not command:
            raise ValueError("empty ffmpeg command")
        head = command[0]
        base = Path(head.replace("\\", "/")).name.lower()
        if base.startswith("ffprobe"):
            if not self.ffprobe_path:
                raise FfmpegUnavailable("ffprobe", self.ffprobe_searched)
            command[0] = self.ffprobe_path
        else:
            if base not in ("ffmpeg", "ffmpeg.exe") and not Path(head).is_file():
                raise PathPolicyError(head, "argv[0] is not ffmpeg")
            if not self.ffmpeg_path:
                raise FfmpegUnavailable("ffmpeg", self.ffmpeg_searched)
            command[0] = self.ffmpeg_path
        return command

    def _validate_argv(self, command: Sequence[str]) -> None:
        skip_next = False
        pending_input_format: str | None = None
        filter_flags = {
            "-filter_complex",
            "-vf",
            "-af",
            "-filter",
            "-lavfi",
            "-filter_complex_script",
        }
        for index, arg in enumerate(command):
            if skip_next:
                skip_next = False
                if command[index - 1] in filter_flags:
                    self._validate_filter_paths(arg)
                elif command[index - 1] == "-f":
                    pending_input_format = arg.lower()
                continue
            if arg in filter_flags:
                skip_next = True
                continue
            if index == 0:
                continue
            if arg == "-f":
                skip_next = True
                continue
            if arg == "-i":
                if index + 1 >= len(command):  # pragma: no cover - malformed
                    raise PathPolicyError(arg, "-i without a value")
                if pending_input_format != "lavfi":
                    self.sandbox.check(command[index + 1], label="input", must_exist=True)
                pending_input_format = None
                continue
            if index == len(command) - 1:
                # Output path: must stay inside data_root.
                self.sandbox.check(arg, label="output")
                continue
            if arg.startswith("-"):
                continue
            lowered = arg.lower()
            if (
                arg.startswith("/")
                or arg.startswith("\\")
                or _DRIVE_RE.match(arg)
                or ".." in re.split(r"[\\/]+", lowered)
            ):
                self.sandbox.check(arg, label="argument")

    def _validate_filter_paths(self, expression: str) -> None:
        for match in _FILTER_PATH_RE.finditer(expression or ""):
            raw = match.group(2) or match.group(3)
            if not raw:
                continue
            cleaned = raw.replace("\\:", ":").replace("\\'", "'").replace('\\"', '"')
            if not cleaned or cleaned.startswith(("http", "data:")):
                continue
            self.sandbox.check(cleaned, label="filter path")
        for match in _FILTER_OPTION_PATH_RE.finditer(expression or ""):
            raw = match.group(1) or match.group(2) or match.group(3)
            if not raw:
                continue
            cleaned = raw.replace("\\:", ":").replace("\\'", "'").replace('\\"', '"')
            if not cleaned or cleaned.startswith(("http", "data:")):
                continue
            if cleaned.replace(".", "").replace("-", "").replace("_", "").isdigit():
                # numeric option value in a filter named e.g. ``input=0``
                continue
            self.sandbox.check(cleaned, label="filter path")

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: int | None = None,
        cancel_event: threading.Event | None = None,
        validate: bool = True,
    ) -> RunResult:
        """Execute one ffmpeg/ffprobe command (list argv, no shell)."""

        if any(isinstance(part, (list, tuple)) for part in argv):
            raise ValueError("argv must be a flat list of strings")
        command = self._binary_for(argv)
        if validate:
            self._validate_argv(command)
        return self._run_raw(command, timeout=timeout, cancel_event=cancel_event)

    def run_all(
        self,
        commands: Sequence[Sequence[str]],
        *,
        timeout: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Run commands in order; stop at the first failure."""

        results: list[RunResult] = []
        error: str | None = None
        for index, command in enumerate(commands):
            result = self.run(command, timeout=timeout, cancel_event=cancel_event)
            results.append(result)
            if not result.ok:
                error = f"command {index} failed: {result.error}"
                break
        return {
            "ok": error is None,
            "error": error,
            "results": [result.to_dict() for result in results],
            "executed": len(results),
            "total": len(commands),
        }

    # -- probing ---------------------------------------------------------

    def probe(self, path: Any) -> ProbeResult:
        """Run ffprobe on a media file (path must be inside data_root)."""

        try:
            target = self.sandbox.check(path, label="probe path", must_exist=True)
        except PathPolicyError as exc:
            return ProbeResult(ok=False, path=str(path), error=exc.reason)
        if not self.ffprobe_path:
            return ProbeResult(
                ok=False, path=str(target), error="ffprobe_unavailable"
            )
        argv = [
            self.ffprobe_path,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(target),
        ]
        result = self._run_raw(argv, timeout=120)
        if not result.ok:
            return ProbeResult(
                ok=False,
                path=str(target),
                error=result.error or "ffprobe_failed",
            )
        try:
            data = json.loads(result.stdout or "{}")
        except ValueError:
            return ProbeResult(
                ok=False, path=str(target), error="ffprobe_output_unparsable"
            )
        streams = data.get("streams") or []
        fmt = data.get("format") or {}
        video_stream = next(
            (stream for stream in streams if stream.get("codec_type") == "video"), None
        )
        audio_stream = next(
            (stream for stream in streams if stream.get("codec_type") == "audio"), None
        )
        duration = _float(fmt.get("duration"))
        video: dict[str, Any] = {}
        if video_stream:
            fps = (
                _fraction(video_stream.get("avg_frame_rate"))
                or _fraction(video_stream.get("r_frame_rate"))
                or 0.0
            )
            stream_duration = _float(video_stream.get("duration"))
            frames = _int(video_stream.get("nb_frames"))
            if frames is None:
                basis = stream_duration if stream_duration is not None else duration
                if basis is not None and fps:
                    frames = round(basis * fps)
            else:
                frames = int(frames)
            video = {
                "codec_name": video_stream.get("codec_name"),
                "width": _int(video_stream.get("width")),
                "height": _int(video_stream.get("height")),
                "fps": round(float(fps), 3) if fps else None,
                "frame_count": frames,
                "duration_sec": stream_duration,
            }
        audio: dict[str, Any] = {}
        if audio_stream:
            audio = {
                "codec_name": audio_stream.get("codec_name"),
                "sample_rate": _int(audio_stream.get("sample_rate")),
                "channels": _int(audio_stream.get("channels")),
                "duration_sec": _float(audio_stream.get("duration")),
            }
        return ProbeResult(
            ok=True,
            path=str(target),
            format_name=fmt.get("format_name"),
            duration_sec=round(duration, 3) if duration is not None else None,
            size_bytes=_int(fmt.get("size")),
            bit_rate=_int(fmt.get("bit_rate")),
            has_video=video_stream is not None,
            has_audio=audio_stream is not None,
            video=video,
            audio=audio,
            stream_count=len(streams),
        )


def _parse_filter_names(text: str) -> set[str]:
    names: set[str] = set()
    for line in (text or "").splitlines():
        match = re.match(r"^\s*[A-Z.]{2,4}\s+(\S+)\s+\S+->", line)
        if match:
            names.add(match.group(1))
    return names


def _parse_encoder_names(text: str) -> set[str]:
    names: set[str] = set()
    for line in (text or "").splitlines():
        match = re.match(r"^\s*[A-Z.]{5,6}\s+(\S+)", line)
        if match:
            names.add(match.group(1))
    return names


def runner_from_settings(settings, *, timeout: int = 900, env: dict[str, str] | None = None) -> FfmpegRunner:
    """Build a runner bound to ``settings.data_root`` (env vars honoured)."""

    base_env = dict(os.environ if env is None else env)
    ffmpeg = base_env.get(FFMPEG_ENV) or None
    ffprobe = base_env.get(FFPROBE_ENV) or None
    return FfmpegRunner(
        settings.data_root,
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        env=base_env,
        timeout=timeout,
    )


def resolve_runner(settings, request=None) -> FfmpegRunner | Any:
    """Return the runner for this request (injected fake wins)."""

    state = getattr(getattr(request, "app", None), "state", None)
    injected = None
    if state is not None:
        injected = getattr(state, "ffmpeg_runner", None)
        if injected is None:
            factory = getattr(state, "ffmpeg_runner_factory", None)
            if callable(factory):
                injected = factory(settings)
    if injected is not None:
        return injected
    return runner_from_settings(settings)


def runner_or_error(settings, request=None):
    """Return ``(runner, error_dict)`` — never raises for a missing binary."""

    runner = resolve_runner(settings, request)
    if getattr(runner, "available", False):
        return runner, None
    diagnostics = {}
    if hasattr(runner, "diagnostics"):
        try:
            diagnostics = runner.diagnostics()
        except Exception:  # pragma: no cover - injected fake
            diagnostics = {}
    return None, {
        "code": "ffmpeg_unavailable",
        "message": "ffmpeg binary was not found (TELA_FFMPEG, "
        "<data_root>/tools/ffmpeg/bin or PATH)",
        "diagnostics": diagnostics,
    }


def path_error(exc: PathPolicyError) -> Error:
    return Error("invalid_path", 422, path=exc.path, reason=exc.reason)
