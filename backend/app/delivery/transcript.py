"""Transcript (ASR / Whisper) provider interface for subtitles + dialogue check.

Plan v4.7 (§4.8, §4.7): subtitles are *re-aligned against the final mix* with
Whisper, and dialogue check compares recognized speech with the English
script.  Subtitle text always comes from the script; ASR only supplies timings
and evidence.

Backends (in priority order, resolved in :func:`resolve_transcript_provider`):

1. ``request`` body ``transcript`` (handled by the callers).
2. ``app.state.whisper`` / ``app.state.transcriber`` (injected fake or real
   provider; any object with ``transcribe(path, language=...)`` or a callable).
3. ``TELA_WHISPER_CMD`` environment variable: an external ASR command such as
   ``whisper --model base --output_format json`` or a small local script.  No
   model is ever downloaded automatically; when the command is unset the
   delivery pipeline reports "no transcript source" instead of fabricating
   segments.

A provider returns a list of segments (``dict`` or object) with ``text`` and
``start``/``end`` (seconds).  :func:`normalize_segments` accepts all common
shapes: faster-whisper segments, OpenAI Whisper JSON, ``{"segments": [...]}``,
a raw SRT string, or a :class:`TranscriptResult`.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .ffmpeg_runner import PathPolicyError, PathSandbox

WHISPER_ENV = "TELA_WHISPER_CMD"

# Patched in tests to exercise the Windows tokenizer on any platform.
_IS_WINDOWS = os.name == "nt"


def _split_command(command: str) -> list[str]:
    """Split a CLI command template into argv (never via a shell).

    POSIX ``shlex.split`` treats backslashes as escapes, which strips the
    separators from Windows paths such as ``D:\\TelaStudio\\...\\python.exe``;
    on Windows split in non-POSIX mode and strip matching surrounding quotes.
    """
    if not _IS_WINDOWS:
        return shlex.split(command)
    parts = shlex.split(command, posix=False)
    cleaned: list[str] = []
    for part in parts:
        if len(part) >= 2 and part[0] == part[-1] and part[0] in ("\"", "'"):
            part = part[1:-1]
        cleaned.append(part)
    return cleaned


WHISPER_TIMEOUT_ENV = "TELA_WHISPER_TIMEOUT"


@runtime_checkable
class TranscriptProvider(Protocol):
    """Anything that can produce timestamped transcript segments for audio."""

    name: str

    def transcribe(self, path: str, language: str | None = None) -> Any: ...


@dataclass(frozen=True)
class TranscriptSegment:
    start_sec: float
    end_sec: float
    text: str
    speaker: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_sec": self.start_sec,
            "end_sec": self.end_sec,
            "text": self.text,
            "speaker": self.speaker,
        }


@dataclass(frozen=True)
class TranscriptResult:
    segments: tuple[TranscriptSegment, ...]
    provider: str = "none"
    language: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "language": self.language,
            "segments": [segment.to_dict() for segment in self.segments],
            "raw": dict(self.raw),
        }


class TranscriptError(RuntimeError):
    """The transcript provider failed (missing binary, bad output, timeout)."""


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

_SRT_TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)


def _parse_srt_string(text: str) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    for match in _SRT_TIME_RE.finditer(text):
        h1, m1, s1, ms1, h2, m2, s2, ms2 = (int(part) for part in match.groups())
        tail = text[match.end() :]
        block = re.split(r"\n\s*\n", tail.strip(), maxsplit=1)
        body = block[0].strip() if block else ""
        lines = [line for line in body.splitlines() if line.strip()]
        if not lines:
            continue
        segments.append(
            {
                "start_sec": h1 * 3600 + m1 * 60 + s1 + ms1 / 1000,
                "end_sec": h2 * 3600 + m2 * 60 + s2 + ms2 / 1000,
                "text": " ".join(lines),
            }
        )
    return segments


def normalize_segments(raw: Any) -> list[dict[str, Any]]:
    """Normalise any supported transcript shape into sorted segments."""

    if raw is None:
        return []
    if isinstance(raw, TranscriptResult):
        return normalize_segments(list(raw.segments))
    if isinstance(raw, TranscriptProvider) and not isinstance(raw, (Mapping, str)):
        return []
    if hasattr(raw, "segments") and not isinstance(raw, (Mapping, str, bytes)):
        raw = raw.segments
    if isinstance(raw, Mapping):
        for key in ("segments", "results", "transcript", "lines"):
            if key in raw:
                return normalize_segments(raw[key])
        return []
    if isinstance(raw, bytes):
        raw = raw.decode("utf8", "replace")
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        if text.startswith(("{", "[")):
            try:
                return normalize_segments(json.loads(text))
            except ValueError:
                pass
        return normalize_segments(_parse_srt_string(text))
    segments: list[dict[str, Any]] = []
    for item in raw or []:
        if isinstance(item, TranscriptSegment):
            data: dict[str, Any] = item.to_dict()
        elif isinstance(item, Mapping):
            data = dict(item)
        elif hasattr(item, "__dict__"):
            data = {**vars(item)}
        else:
            continue
        text_value = data.get("text")
        if text_value is None or not str(text_value).strip():
            continue
        start = data.get("start_sec", data.get("start", data.get("start_time")))
        end = data.get("end_sec", data.get("end", data.get("end_time")))
        if start is None or end is None:
            continue
        try:
            start_f, end_f = float(start), float(end)
        except (TypeError, ValueError):
            continue
        if start_f < 0:
            start_f = 0.0
        if end_f <= start_f:
            end_f = start_f + 0.01
        segments.append(
            {
                "start_sec": start_f,
                "end_sec": end_f,
                "text": str(text_value).strip(),
                "speaker": data.get("speaker"),
            }
        )
    segments.sort(key=lambda s: (s["start_sec"], s["end_sec"]))
    return segments


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------


class NullTranscriptProvider:
    """Explicit "no ASR configured" provider (never fabricates segments)."""

    name = "none"

    def transcribe(self, path: str, language: str | None = None) -> list[dict[str, Any]]:
        return []


class HostTranscriberProvider:
    """Wrap an injected object/callable (``app.state.whisper`` / ``transcriber``)."""

    def __init__(self, provider: Any, name: str):
        self._provider = provider
        self.name = name
        self._callable = not hasattr(provider, "transcribe")

    def transcribe(self, path: str, language: str | None = None) -> Any:
        provider = self._provider
        if hasattr(provider, "transcribe"):
            try:
                return provider.transcribe(path, language=language)
            except TypeError:
                return provider.transcribe(path)
        if callable(provider):
            try:
                return provider(path, language=language)
            except TypeError:
                return provider(path)
        return provider


class WhisperCliProvider:
    """Run an external Whisper-compatible CLI (``TELA_WHISPER_CMD``).

    The command template is split with :func:`shlex.split` (list args, never a
    shell) and executed with the audio path appended.  The CLI may print JSON /
    SRT to stdout or write ``<stem>.json`` / ``<stem>.srt`` into an output
    directory (``--output_dir`` uses a sandboxed temp dir under data_root).
    """

    name = "env.TELA_WHISPER_CMD"

    def __init__(
        self,
        command: str | Sequence[str],
        *,
        sandbox: PathSandbox | None = None,
        timeout: int = 900,
        env: dict[str, str] | None = None,
    ):
        parts = _split_command(command) if isinstance(command, str) else list(command)
        if not parts:
            raise TranscriptError("TELA_WHISPER_CMD is empty")
        self.argv = parts
        self.sandbox = sandbox
        self.timeout = timeout
        self.env = env

    def _output_dir(self, audio_path: str) -> Path:
        base = Path(audio_path).resolve().parent
        candidate = base / ".whisper_out"
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate

    def transcribe(self, path: str, language: str | None = None) -> Any:
        if self.sandbox is not None:
            try:
                audio = self.sandbox.check(path, label="whisper audio", must_exist=True)
            except PathPolicyError as exc:
                raise TranscriptError(f"{exc.reason}: {exc.path}") from exc
        else:
            audio = Path(path)
        argv = [*self.argv]
        if not any("{" in part and "}" in part for part in argv):
            argv.append(str(audio))
        else:
            argv = [
                part.replace("{audio}", str(audio)).replace("{language}", language or "")
                for part in argv
            ]
        if language and "--language" not in argv:
            argv.extend(["--language", language])
        out_dir = self._output_dir(str(audio))
        joined = " ".join(self.argv)
        if "{out}" in joined:
            argv = [part.replace("{out}", str(out_dir)) for part in argv]
        elif (
            "whisper" in Path(self.argv[0]).name.lower()
            and "--output_dir" not in argv
            and "-o" not in argv
        ):
            argv.extend(["--output_dir", str(out_dir), "--output_format", "json"])
        env = dict(os.environ if self.env is None else self.env)
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf8",
                errors="replace",
                timeout=self.timeout,
                check=False,
                env=env,
                cwd=str(out_dir),
            )
        except FileNotFoundError as exc:
            raise TranscriptError(f"whisper command not found: {argv[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise TranscriptError(f"whisper timed out after {self.timeout}s") from exc
        except OSError as exc:
            raise TranscriptError(f"whisper could not start: {exc}") from exc
        candidates: list[str] = []
        if proc.stdout and proc.stdout.strip():
            candidates.append(proc.stdout)
        for suffix in (".json", ".srt", ".txt"):
            produced = out_dir / f"{audio.stem}{suffix}"
            if produced.is_file():
                candidates.append(produced.read_text(encoding="utf8", errors="replace"))
        for text in candidates:
            segments = normalize_segments(text)
            if segments:
                return segments
        if proc.returncode != 0:
            raise TranscriptError(
                f"whisper exited {proc.returncode}: {(proc.stderr or '')[-500:]}"
            )
        return []


def provider_from_env(
    env: Mapping[str, str] | None = None,
    *,
    sandbox: PathSandbox | None = None,
) -> TranscriptProvider | None:
    """Build a Whisper CLI provider from ``TELA_WHISPER_CMD`` when configured."""

    source = dict(os.environ if env is None else env)
    command = (source.get(WHISPER_ENV) or "").strip()
    if not command:
        return None
    try:
        timeout = int(source.get(WHISPER_TIMEOUT_ENV) or 900)
    except ValueError:
        timeout = 900
    try:
        return WhisperCliProvider(
            command, sandbox=sandbox, timeout=timeout, env=source
        )
    except TranscriptError:
        return None


def resolve_transcript_provider(
    request,
    *,
    sandbox: PathSandbox | None = None,
    env: Mapping[str, str] | None = None,
) -> TranscriptProvider | None:
    """Return the configured transcript provider, or None when unavailable."""

    state = getattr(getattr(request, "app", None), "state", None)
    if state is not None:
        for attr in ("whisper", "transcriber", "subtitle_transcriber", "dialogue_transcriber"):
            hook = getattr(state, attr, None)
            if hook is not None:
                return HostTranscriberProvider(hook, f"app.state.{attr}")
    return provider_from_env(env, sandbox=sandbox)


def text_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()
