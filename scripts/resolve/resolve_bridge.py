#!/usr/bin/env python3
"""DaVinci Resolve bridge for Tela Studio delivery exports.

The Delivery API exports a frozen cut as FCPXML or EDL
(``GET /events/{ep}/resolve-export``).  This script takes that export file,
connects to a locally running DaVinci Resolve through Resolve's Python
scripting API (``DaVinciResolveScript``), imports it as a new timeline inside a
new (or existing) project, optionally adds a subtitle track / SRT, saves the
project and emits a JSON receipt (stdout + optional ``--receipt`` file).

It works with either:

* Resolve's bundled interpreter (Resolve 21.1+
  ``ResolvePython/ResolvePython.exe`` imports ``DaVinciResolveScript`` out of
  the box), or
* a regular Python 3.12+ interpreter with ``RESOLVE_SCRIPT_API`` /
  ``RESOLVE_SCRIPT_LIB`` / ``PYTHONPATH`` pointing at the Resolve install.

When Resolve is installed but not running, pass ``--launch-nogui`` to start
``Resolve.exe -nogui`` for the duration of the bridge run (``--stop-resolve``
terminates it afterwards).  Resolve Studio also supports external scripting
from a GUI session; the bridge reuses whichever instance is already running
(``--launch-gui`` starts the GUI when none is running).  A GUI / already
running instance requires ``Preferences > System > General > External
scripting using`` to be set to ``Local`` (Resolve Studio).

Optional extras:

* ``--render`` renders the imported timeline through the Project Render API
  (``SetCurrentRenderFormatAndCodec`` / ``SetRenderSettings`` /
  ``AddRenderJob`` / ``StartRendering`` / ``GetRenderJobStatus``) and records
  the produced file(s) in the receipt.
* ``--subtitle`` places SRT cues on the timeline's subtitle track.  Resolve
  21.2 appends subtitle cues after the end of the timeline regardless of
  ``recordFrame``; the bridge moves the cues back to their SRT timestamps with
  ``Timeline.MoveItems`` and verifies the cue positions, falling back to a
  rollback + empty subtitle track when repositioning fails.

Every failure is returned as a structured receipt
(``ok=false`` + ``error.code``/``error.message``) and a non-zero exit code so
callers never mistake an import failure for a successful push.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = "tela.resolve_bridge.receipt.v1"
DEFAULT_CONNECT_TIMEOUT = 120.0
_NAME_RE = re.compile(r"^[\w .\-()]+$")
_MAX_NAME_LEN = 120
_NO_RESULT = object()


class BridgeError(Exception):
    """Structured bridge failure (mapped to a receipt by :func:`run_bridge`)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        exit_code: int = 1,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.exit_code = exit_code


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _first_existing(candidates: list[Path]) -> Path | None:
    for candidate in candidates:
        try:
            if candidate and candidate.exists():
                return candidate
        except OSError:
            continue
    return None


def _candidate_install_dirs() -> list[Path]:
    roots: list[Path] = []
    if os.name == "nt":
        for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env_name)
            if base:
                roots.append(Path(base) / "Blackmagic Design" / "DaVinci Resolve")
        roots.extend(
            [
                Path(r"C:\Program Files\Blackmagic Design\DaVinci Resolve"),
                Path(r"C:\Program Files (x86)\Blackmagic Design\DaVinci Resolve"),
            ]
        )
        # Custom installs are common (for example A:\app\Blackmagic Design\...).
        drives = (
            list(os.listdrives())
            if hasattr(os, "listdrives")
            else [f"{letter}:\\" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
        )
        for drive in drives:
            roots.append(Path(drive) / "app" / "Blackmagic Design" / "DaVinci Resolve")
    elif sys.platform == "darwin":
        roots.append(Path("/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents"))
    else:
        roots.append(Path("/opt/resolve"))
    return roots


def install_dir_from_env(env: dict[str, str] | None = None) -> Path | None:
    source = os.environ if env is None else env
    for name in ("TELA_RESOLVE_INSTALL_DIR", "RESOLVE_INSTALL_DIR"):
        raw = (source.get(name) or "").strip()
        if raw:
            candidate = Path(raw)
            if candidate.exists():
                return candidate
    return None


def detect_install_dir(
    explicit: str | Path | None = None,
    env: dict[str, str] | None = None,
) -> Path | None:
    """Return the Resolve install directory when it exists on this host."""

    if explicit:
        candidate = Path(explicit)
        if candidate.exists():
            return candidate
    from_env = install_dir_from_env(env)
    if from_env is not None:
        return from_env
    return _first_existing(_candidate_install_dirs())


def default_script_api(install_dir: Path | None = None, env: dict[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    configured = (source.get("RESOLVE_SCRIPT_API") or "").strip()
    if configured:
        return Path(configured)
    if os.name == "nt":
        program_data = source.get("PROGRAMDATA") or r"C:\ProgramData"
        return (
            Path(program_data)
            / "Blackmagic Design"
            / "DaVinci Resolve"
            / "Support"
            / "Developer"
            / "Scripting"
        )
    if sys.platform == "darwin":
        return Path(
            "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting"
        )
    return Path("/opt/resolve/Developer/Scripting")


def _lib_filename() -> str:
    if os.name == "nt":
        return "fusionscript.dll"
    if sys.platform == "darwin":
        return "fusionscript.so"
    return "fusionscript.so"


def default_script_lib(install_dir: Path | None, env: dict[str, str] | None = None) -> Path | None:
    source = os.environ if env is None else env
    configured = (source.get("RESOLVE_SCRIPT_LIB") or "").strip()
    if configured:
        return Path(configured)
    if install_dir is None:
        return None
    if sys.platform == "darwin":
        candidate = install_dir / "Libraries" / "Fusion" / _lib_filename()
    else:
        candidate = install_dir / _lib_filename()
    return candidate


def resolve_python_executable(install_dir: Path | None, env: dict[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    configured = (source.get("TELA_RESOLVE_PYTHON") or "").strip()
    if configured:
        return configured
    if install_dir is not None:
        if os.name == "nt":
            candidates = [
                install_dir / "ResolvePython" / "ResolvePython.exe",
                install_dir / "ResolvePython" / "ResolvePython",
            ]
        else:
            candidates = [install_dir / "ResolvePython" / "ResolvePython"]
        found = _first_existing(candidates)
        if found is not None:
            return str(found)
    return sys.executable


def build_script_env(
    install_dir: Path | None,
    *,
    script_api: str | Path | None = None,
    script_lib: str | Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return a copy of the environment with Resolve scripting variables set."""

    merged = dict(os.environ if env is None else env)
    api = Path(script_api) if script_api else default_script_api(install_dir, merged)
    lib = Path(script_lib) if script_lib else default_script_lib(install_dir, merged)
    merged["RESOLVE_SCRIPT_API"] = str(api)
    if lib is not None:
        merged["RESOLVE_SCRIPT_LIB"] = str(lib)
    modules = api / "Modules"
    existing_pythonpath = merged.get("PYTHONPATH") or ""
    entries = [str(modules)]
    if existing_pythonpath:
        entries.append(existing_pythonpath)
    merged["PYTHONPATH"] = os.pathsep.join(entries)
    return merged


def load_resolve_module(env: dict[str, str]):
    """Import ``DaVinciResolveScript`` with the prepared environment."""

    os.environ.update(
        {
            key: value
            for key, value in env.items()
            if key in ("RESOLVE_SCRIPT_API", "RESOLVE_SCRIPT_LIB", "PYTHONPATH")
        }
    )
    modules = Path(env.get("RESOLVE_SCRIPT_API", "")) / "Modules"
    if modules.is_dir() and str(modules) not in sys.path:
        sys.path.insert(0, str(modules))
    import DaVinciResolveScript  # type: ignore[import-not-found]

    return DaVinciResolveScript


def connect_resolve(api_module) -> Any | None:
    try:
        return api_module.scriptapp("Resolve")
    except Exception:
        return None


def launch_resolve_nogui(
    install_dir: Path,
    env: dict[str, str],
    *,
    popen=None,
) -> subprocess.Popen:
    return _launch_resolve(install_dir, env, ["-nogui"], popen=popen, gui=False)


def launch_resolve_gui(
    install_dir: Path,
    env: dict[str, str],
    *,
    popen=None,
) -> subprocess.Popen:
    return _launch_resolve(install_dir, env, [], popen=popen, gui=True)


def _resolve_executable_candidates(install_dir: Path) -> list[Path]:
    return [
        install_dir / "Resolve.exe",
        install_dir / "DaVinci Resolve.app" / "Contents" / "MacOS" / "Resolve",
        # macOS install detection points at "<DaVinci Resolve.app>/Contents".
        install_dir / "MacOS" / "Resolve",
        install_dir / "bin" / "resolve",
    ]


def find_resolve_executable(install_dir: Path) -> Path | None:
    """First existing Resolve executable under ``install_dir`` (any platform)."""

    return _first_existing(_resolve_executable_candidates(install_dir))


def _find_app_bundle(install_dir: Path) -> Path | None:
    """Locate the macOS ``.app`` bundle that contains ``install_dir``."""

    if install_dir.suffix == ".app":
        return install_dir
    if install_dir.name == "Contents" and install_dir.parent.suffix == ".app":
        return install_dir.parent
    candidate = install_dir / "DaVinci Resolve.app"
    if candidate.is_dir():
        return candidate
    return None


def _launch_resolve(
    install_dir: Path,
    env: dict[str, str],
    args: list[str],
    *,
    popen=None,
    gui: bool = False,
) -> subprocess.Popen:
    exe = find_resolve_executable(install_dir)
    if exe is None:
        raise BridgeError(
            "resolve_not_installed",
            f"Resolve executable not found under {install_dir}",
            details={"install_dir": str(install_dir)},
        )
    spawn = popen or subprocess.Popen
    # Resolve embeds its own Python/Fusion; external PYTHON* variables (and
    # RESOLVE_SCRIPT_* pointing at a specific fusionscript build) can crash
    # Resolve on startup, so keep the child environment clean.
    launch_env = {
        key: value
        for key, value in env.items()
        if not key.upper().startswith(("PYTHON", "RESOLVE_SCRIPT_"))
    }
    command = [str(exe), *args]
    cwd = str(install_dir)
    if gui and sys.platform == "darwin":
        # Spawning the bundle binary directly (e.g. from an SSH-like shell
        # context) produces a GUI instance that never mounts the project
        # database and writes no logs; `open` routes a GUI launch through the
        # user's GUI session via LaunchServices.  Headless `-nogui` launches
        # keep spawning the executable directly so --stop-resolve can still
        # terminate the process tree it started.  Note: `open` returns
        # immediately, so --stop-resolve cannot terminate a GUI instance
        # launched this way.
        bundle = _find_app_bundle(install_dir)
        if bundle is not None:
            command = ["open", str(bundle)]
            if args:
                command += ["--args", *args]
            cwd = str(bundle.parent)
    try:
        proc = spawn(
            command,
            cwd=cwd,
            env=launch_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise BridgeError(
            "resolve_start_failed",
            f"Failed to launch Resolve ({' '.join(args) or 'gui'}): {exc}",
            details={"install_dir": str(install_dir)},
        ) from exc
    return proc


def stop_process_tree(proc, *, timeout: float = 10.0) -> None:
    """Best-effort process-tree shutdown for a Resolve instance we launched."""

    if proc is None:
        return
    pid = getattr(proc, "pid", None)
    try:
        if proc.poll() is not None:
            return
    except Exception:
        pass
    if os.name == "nt" and pid is not None:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    else:
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=timeout)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


EXTERNAL_SCRIPTING_PREFERENCE = (
    "Preferences > System > General > External scripting using"
)
_EXTERNAL_SCRIPT_RE = re.compile(
    r"external[\s_.-]*script(?:ing)?[^\n\r:=]{0,48}[:=]\s*['\"]?(none|local|network)",
    re.IGNORECASE,
)
_EXTERNAL_SCRIPT_ENV = "TELA_RESOLVE_EXTERNAL_SCRIPTING"


def external_scripting_config_candidates(
    env: dict[str, str] | None = None,
) -> list[Path]:
    """Best-effort locations of Resolve's preference files (read-only)."""

    source = os.environ if env is None else env
    paths: list[Path] = []
    if os.name == "nt":
        appdata = source.get("APPDATA")
        if appdata:
            base = Path(appdata) / "Blackmagic Design" / "DaVinci Resolve"
            paths.extend(
                [
                    base / "Preferences" / "config.dat",
                    base / "Preferences" / "config.dat.bak",
                    base / "Preferences" / "config.user.xml",
                    base / "Preferences" / "UI.preset",
                ]
            )
        programdata = source.get("PROGRAMDATA") or r"C:\ProgramData"
        paths.extend(
            [
                Path(programdata)
                / "Blackmagic Design"
                / "DaVinci Resolve"
                / "config.dat",
                Path(programdata)
                / "Blackmagic Design"
                / "DaVinci Resolve"
                / "config.bin",
            ]
        )
    elif sys.platform == "darwin":
        home = Path(source.get("HOME") or Path.home())
        base = (
            home
            / "Library"
            / "Application Support"
            / "Blackmagic Design"
            / "DaVinci Resolve"
        )
        # Resolve 21.2 on macOS keeps its preferences under
        # ~/Library/Preferences/Blackmagic Design/DaVinci Resolve/ (config.dat,
        # config.user.xml, UI.preset, ...); the Application Support locations
        # are kept as legacy candidates.
        prefs = home / "Library" / "Preferences" / "Blackmagic Design" / "DaVinci Resolve"
        paths.extend(
            [
                base / "Preferences" / "config.dat",
                base / "config.dat",
                prefs / "config.dat",
                prefs / "config.dat.bak",
                prefs / "config.user.xml",
                prefs / "UI.preset",
                prefs / "user.data.xml",
                home
                / "Library"
                / "Preferences"
                / "com.blackmagic-design.DaVinciResolve.plist",
            ]
        )
    else:
        home = Path(source.get("HOME") or Path.home())
        paths.extend(
            [
                home
                / ".config"
                / "Blackmagic Design"
                / "DaVinci Resolve"
                / "config.dat",
                Path("/opt/resolve/config.dat"),
            ]
        )
    return paths


def detect_external_scripting(
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Report Resolve's ``External scripting using`` preference when detectable.

    Resolve 21.2 on gpu-host does not persist this value in a readable text
    preference on a fresh install, so ``detected`` can honestly be
    ``"unknown"``; the hint still tells operators exactly which UI setting to
    verify for GUI / existing-instance scripting.  ``TELA_RESOLVE_EXTERNAL_SCRIPTING``
    (``none`` / ``local`` / ``network``) lets an operator supply the value.
    """

    source = os.environ if env is None else env
    override = (source.get(_EXTERNAL_SCRIPT_ENV) or "").strip().lower()
    base = {
        "required": "local",
        "preference": EXTERNAL_SCRIPTING_PREFERENCE,
    }
    if override in ("none", "local", "network"):
        return {
            **base,
            "detected": override,
            "source": "env",
            "ok": override in ("local", "network"),
            "note": (
                f"{EXTERNAL_SCRIPTING_PREFERENCE} reported as {override!r} via "
                f"{_EXTERNAL_SCRIPT_ENV}."
            ),
        }
    for path in external_scripting_config_candidates(env):
        try:
            if not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
                continue
            raw = path.read_bytes()
        except OSError:
            continue
        for text in (
            raw.decode("utf8", errors="ignore"),
            raw.decode("utf-16-le", errors="ignore"),
        ):
            match = _EXTERNAL_SCRIPT_RE.search(text)
            if match:
                detected = match.group(1).lower()
                return {
                    **base,
                    "detected": detected,
                    "source": "config_file",
                    "ok": detected in ("local", "network"),
                    "note": (
                        f"Detected {detected!r} for {EXTERNAL_SCRIPTING_PREFERENCE}."
                    ),
                }
    return {
        **base,
        "detected": "unknown",
        "source": "not_detected",
        "ok": None,
        "note": (
            "Resolve did not store a readable external-scripting preference on "
            "this host; set Preferences > System > General > External scripting "
            "using to 'Local' before connecting to a GUI / already running "
            "instance (headless -nogui works without it)."
        ),
    }


def external_scripting_hint() -> str:
    return (
        f"Set {EXTERNAL_SCRIPTING_PREFERENCE} to 'Local' (Resolve Studio) for "
        "GUI / existing-instance scripting, or pass --launch-nogui / --launch-gui."
    )


def wait_for_resolve(
    *,
    api_module=None,
    timeout: float = DEFAULT_CONNECT_TIMEOUT,
    poll_interval: float = 1.0,
    clock=time.monotonic,
    sleep=time.sleep,
    connect=connect_resolve,
    external_scripting: dict[str, Any] | None = None,
) -> tuple[Any, float]:
    """Poll ``scriptapp('Resolve')`` until a Resolve instance is ready."""

    started = clock()
    deadline = started + max(0.1, float(timeout))
    last_error: Exception | None = None
    module = api_module
    while True:
        if module is None:
            try:
                module = load_resolve_module(build_script_env(detect_install_dir()))
            except Exception as exc:  # pragma: no cover - depends on host install
                last_error = exc
                module = None
        if module is not None:
            try:
                resolve = connect(module)
            except Exception as exc:
                last_error = exc
                resolve = None
            if resolve is not None:
                return resolve, max(0.0, clock() - started)
        now = clock()
        if now >= deadline:
            message = "DaVinci Resolve is not running or its scripting API is unreachable"
            if last_error is not None:
                message += f" ({type(last_error).__name__}: {last_error})"
            raise BridgeError(
                "resolve_not_running",
                message,
                details={
                    "waited_sec": round(max(0.0, now - started), 2),
                    "hint": (
                        "Start DaVinci Resolve (GUI or `Resolve.exe -nogui`), set "
                        "Preferences > System > General > External scripting using = "
                        "Local, or pass --launch-nogui / --launch-gui."
                    ),
                    "external_scripting": (
                        external_scripting
                        if external_scripting is not None
                        else detect_external_scripting()
                    ),
                },
                exit_code=2,
            )
        sleep(min(poll_interval, max(0.0, deadline - now)))


def _safe_call(target: Any, name: str, *args, default=None, **kwargs):
    method = getattr(target, name, None)
    if method is None:
        return default
    try:
        return method(*args, **kwargs)
    except Exception:
        return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _unique_name(base: str, existing: list[str]) -> str:
    if base not in existing:
        return base
    for index in range(2, 1000):
        candidate = f"{base}_{index}"
        if candidate not in existing:
            return candidate
    return f"{base}_{int(time.time())}"


def _validate_name(value: str, kind: str) -> str:
    name = str(value or "").strip()
    if not name:
        raise BridgeError(
            f"invalid_{kind}_name", f"{kind} name must be non-empty"
        )
    if len(name) > _MAX_NAME_LEN:
        raise BridgeError(
            f"invalid_{kind}_name",
            f"{kind} name must be at most {_MAX_NAME_LEN} characters",
        )
    if name.startswith("-") or not _NAME_RE.fullmatch(name):
        raise BridgeError(
            f"invalid_{kind}_name",
            f"{kind} name contains unsupported characters",
            details={
                "allowed": r"letters/digits/underscore/space/.-() and CJK characters; no leading '-'"
            },
        )
    return name


def _item_name(item: Any) -> str:
    name = _safe_call(item, "GetName", default=None)
    if name is None:
        name = _safe_call(item, "GetMediaPoolItem", default=None)
        if name is not None:
            name = _safe_call(name, "GetName", default=None)
    return str(name) if name is not None else ""


def _collect_timeline(timeline: Any) -> dict[str, Any]:
    start_frame = _as_int(_safe_call(timeline, "GetStartFrame", default=0))
    end_frame = _as_int(_safe_call(timeline, "GetEndFrame", default=0))
    track_counts = {}
    tracks: list[dict[str, Any]] = []
    for track_type in ("video", "audio", "subtitle"):
        count = _as_int(_safe_call(timeline, "GetTrackCount", track_type, default=0))
        track_counts[track_type] = count
        for index in range(1, count + 1):
            items = _safe_call(
                timeline, "GetItemListInTrack", track_type, index, default=[]
            )
            items = list(items or [])
            tracks.append(
                {
                    "type": track_type,
                    "index": index,
                    "item_count": len(items),
                    "items": [_item_name(item) for item in items[:64]],
                }
            )
    settings = _safe_call(timeline, "GetSettings", default={}) or {}
    if not isinstance(settings, dict):
        settings = {}
    timeline_settings = {
        key: settings.get(key)
        for key in (
            "timelineName",
            "timelineFrameRate",
            "timelinePlaybackFrameRate",
            "timelineResolutionWidth",
            "timelineResolutionHeight",
            "timelineStartTimecode",
        )
        if key in settings
    }
    return {
        "name": str(_safe_call(timeline, "GetName", default="") or ""),
        "start_frame": start_frame,
        "end_frame": end_frame,
        "frame_span": max(0, end_frame - start_frame),
        "reported_frames": max(0, end_frame - start_frame),
        "track_counts": track_counts,
        "tracks": tracks,
        "settings": timeline_settings,
    }


def _import_subtitle_media(media_pool: Any, subtitle_path: Path) -> list[Any]:
    """Best-effort SRT import into the media pool (version tolerant)."""

    # Resolve 21.2 accepts a list of path strings; the dict form is kept as a
    # fallback for older builds and returns [] on 21.2.
    attempts = [
        ([str(subtitle_path)],),
        ([{"FilePath": str(subtitle_path)}],),
    ]
    last_error: Exception | None = None
    for args in attempts:
        try:
            items = media_pool.ImportMedia(*args)
        except Exception as exc:
            last_error = exc
            continue
        if items:
            return list(items)
    if last_error is not None:
        raise last_error
    return []


_SRT_TIME_RE = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")


def parse_srt_cues(subtitle_path: Path) -> dict[str, Any]:
    """Parse an SRT file into cue timings (seconds) for placement verification."""

    try:
        raw = subtitle_path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        return {"ok": False, "cues": [], "count": 0, "error": f"{type(exc).__name__}: {exc}"}
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    cues: list[dict[str, Any]] = []
    if text:
        for block in re.split(r"\n\s*\n+", text):
            lines = [line.strip() for line in block.split("\n") if line.strip()]
            timing_line = next((line for line in lines if "-->" in line), None)
            if timing_line is None:
                continue
            left, _, right = timing_line.partition("-->")
            start_match = _SRT_TIME_RE.search(left)
            end_match = _SRT_TIME_RE.search(right.split(" ", 1)[0] or right)
            if start_match is None or end_match is None:
                continue

            def _seconds(match: re.Match) -> float:
                hours, minutes, seconds, millis = match.groups()
                return (
                    int(hours) * 3600
                    + int(minutes) * 60
                    + int(seconds)
                    + int(millis.ljust(3, "0")) / 1000.0
                )

            timing_index = lines.index(timing_line)
            cues.append(
                {
                    "index": len(cues) + 1,
                    "start_sec": _seconds(start_match),
                    "end_sec": _seconds(end_match),
                    "text": "\n".join(lines[timing_index + 1 :]),
                }
            )
    if not cues:
        return {
            "ok": False,
            "cues": [],
            "count": 0,
            "error": "no SRT cues with valid timestamps were found",
        }
    return {"ok": True, "cues": cues, "count": len(cues), "error": None}


def _timeline_fps(timeline: Any) -> float:
    settings = _safe_call(timeline, "GetSettings", default={}) or {}
    raw = None
    if isinstance(settings, dict):
        raw = settings.get("timelineFrameRate") or settings.get("timelinePlaybackFrameRate")
    fps = _as_float(raw, 24.0)
    if not 0 < fps <= 240:
        fps = 24.0
    return fps


def _subtitle_snapshot(timeline: Any) -> list[dict[str, Any]]:
    """Return every subtitle cue item across subtitle tracks with its frames."""

    count = _as_int(_safe_call(timeline, "GetTrackCount", "subtitle", default=0))
    items: list[dict[str, Any]] = []
    for track_index in range(1, count + 1):
        raw_items = _safe_call(
            timeline, "GetItemListInTrack", "subtitle", track_index, default=[]
        ) or []
        for item in list(raw_items):
            items.append(
                {
                    "track": track_index,
                    "name": _item_name(item),
                    "start": _as_float(_safe_call(item, "GetStart", default=0.0)),
                    "end": _as_float(_safe_call(item, "GetEnd", default=0.0)),
                    "duration": _as_float(_safe_call(item, "GetDuration", default=0.0)),
                    "_item": item,
                }
            )
    return items


def _public_cues(items: list[dict[str, Any]], limit: int = 32) -> list[dict[str, Any]]:
    return [
        {
            "track": entry.get("track"),
            "name": entry.get("name"),
            "start": round(float(entry.get("start") or 0.0), 3),
            "end": round(float(entry.get("end") or 0.0), 3),
            "duration": round(float(entry.get("duration") or 0.0), 3),
        }
        for entry in items[:limit]
    ]


def _cues_match(
    reported: list[dict[str, Any]],
    expected: list[dict[str, Any]],
    *,
    tolerance: float = 1.0,
) -> bool | None:
    if not expected:
        return None
    if len(reported) != len(expected):
        return False
    reported_sorted = sorted(reported, key=lambda entry: float(entry.get("start") or 0.0))
    expected_sorted = sorted(expected, key=lambda entry: float(entry.get("start") or 0.0))
    for got, want in zip(reported_sorted, expected_sorted, strict=False):
        if abs(float(got.get("start") or 0.0) - float(want["start"])) > tolerance:
            return False
        if abs(float(got.get("end") or 0.0) - float(want["end"])) > tolerance:
            return False
    return True


def _rollback_subtitle_import(
    timeline: Any,
    appended: Any,
    info: dict[str, Any],
    warnings: list[str],
    *,
    end_before: int,
    end_after: int,
    reason: str,
) -> None:
    """Undo an SRT append that extended the timeline (existing fallback)."""

    if info["track_count_before"] == 0:
        track_count = _as_int(
            _safe_call(timeline, "GetTrackCount", "subtitle", default=0)
        )
        for track_index in range(track_count, 0, -1):
            _safe_call(timeline, "DeleteTrack", "subtitle", track_index)
        rolled_back = (
            _as_int(_safe_call(timeline, "GetTrackCount", "subtitle", default=-1)) == 0
        )
    else:
        rolled_back = bool(
            _safe_call(timeline, "DeleteClips", list(appended or []), False)
        )
    end_after_rollback = _as_int(_safe_call(timeline, "GetEndFrame", default=end_after))
    info["timeline_extended"] = True
    info["rolled_back"] = rolled_back
    info["timeline_end_after_rollback"] = end_after_rollback
    info["timeline_end_restored"] = end_after_rollback <= end_before + 1
    info["srt_imported"] = False
    info["method"] = "rollback"
    if rolled_back and info["timeline_end_restored"]:
        warning = (
            "subtitle import extended the timeline "
            f"({end_before} -> {end_after} frames); rolled back "
            f"(Resolve scripting appends subtitle cues after the timeline end{reason})"
        )
    else:
        warning = (
            "subtitle import extended the timeline "
            f"({end_before} -> {end_after} frames) and rollback failed "
            f"(rolled_back={rolled_back}, end={end_after_rollback}{reason})"
        )
    warnings.append(warning)
    info["note"] = warning


def _add_subtitle(
    media_pool: Any,
    timeline: Any,
    subtitle_path: Path | None,
    *,
    include_track: bool,
    warnings: list[str],
) -> dict[str, Any]:
    before = _as_int(_safe_call(timeline, "GetTrackCount", "subtitle", default=0))
    timeline_start = _as_int(_safe_call(timeline, "GetStartFrame", default=0))
    timeline_end_before = _as_int(_safe_call(timeline, "GetEndFrame", default=0))
    info: dict[str, Any] = {
        "requested": bool(subtitle_path is not None or include_track),
        "path": str(subtitle_path) if subtitle_path is not None else None,
        "srt_imported": False,
        "track_added": False,
        "method": None,
        "track_count_before": before,
        "track_count_after": before,
        "timeline_start_frame": timeline_start,
        "timeline_end_before": timeline_end_before,
        "timeline_end_after_append": None,
        "moved": False,
        "cue_count": 0,
        "cue_count_expected": 0,
        "cues_match": None,
        "reported_cues": [],
        "note": None,
    }
    if subtitle_path is not None:
        if not subtitle_path.is_file():
            warning = f"subtitle file not found: {subtitle_path}"
            warnings.append(warning)
            info["note"] = warning
        else:
            try:
                if before == 0:
                    added = bool(_safe_call(timeline, "AddTrack", "subtitle", default=False))
                    info["track_added"] = added
                    if not added:
                        warnings.append("could not add subtitle track")
                items = _import_subtitle_media(media_pool, subtitle_path)
                if items:
                    appended = None
                    end_before = timeline_end_before
                    attempts = [
                        [
                            {
                                "mediaPoolItem": item,
                                "recordFrame": timeline_start,
                                "trackIndex": 1,
                            }
                            for item in items
                        ],
                        items,
                    ]
                    for payload in attempts:
                        try:
                            appended = media_pool.AppendToTimeline(payload)
                        except Exception:
                            appended = None
                        if appended:
                            break
                    if appended:
                        end_after_append = _as_int(
                            _safe_call(timeline, "GetEndFrame", default=end_before)
                        )
                        info["timeline_end_after_append"] = end_after_append
                        extended = end_after_append > end_before + 1
                        snapshot = _subtitle_snapshot(timeline)
                        info["cue_count"] = len(snapshot)
                        info["reported_cues"] = _public_cues(snapshot)
                        fps = _timeline_fps(timeline)
                        parsed = parse_srt_cues(subtitle_path)
                        expected: list[dict[str, Any]] = []
                        if parsed["ok"]:
                            expected = [
                                {
                                    "start": timeline_start
                                    + round(cue["start_sec"] * fps),
                                    "end": timeline_start
                                    + round(cue["end_sec"] * fps),
                                }
                                for cue in parsed["cues"]
                            ]
                            info["cue_count_expected"] = len(expected)
                        elif subtitle_path is not None:
                            warnings.append(
                                f"could not parse SRT cue timings: {parsed.get('error')}"
                            )
                        raw_items = [entry["_item"] for entry in snapshot]
                        if not snapshot and items:
                            raw_items = list(appended) if appended else []
                        current_match = _cues_match(snapshot, expected)
                        needs_move = bool(
                            snapshot
                            and expected
                            and (extended or current_match is False)
                        )
                        if needs_move:
                            target_start = expected[0]["start"]
                            moved = bool(
                                _safe_call(
                                    timeline,
                                    "MoveItems",
                                    raw_items,
                                    {"trackIndex": 1, "startFrame": target_start},
                                    False,
                                    default=False,
                                )
                            )
                            info["moved"] = moved
                            if moved:
                                after = _subtitle_snapshot(timeline)
                                info["cue_count"] = len(after)
                                info["reported_cues"] = _public_cues(after)
                                updated_match = _cues_match(after, expected)
                                info["cues_match"] = updated_match
                                timeline_end_after = _as_int(
                                    _safe_call(timeline, "GetEndFrame", default=end_after_append)
                                )
                                info["timeline_end_after"] = timeline_end_after
                                restored = timeline_end_after <= end_before + 1
                                info["timeline_end_restored"] = restored
                                if updated_match and restored:
                                    info["srt_imported"] = True
                                    info["timeline_extended"] = extended
                                    info["rolled_back"] = False
                                    info["method"] = "append_move_items"
                                    info["note"] = (
                                        "SRT cues imported onto the subtitle track and "
                                        "repositioned to their SRT timestamps via "
                                        "Timeline.MoveItems (Resolve appends cues after the "
                                        "timeline end; recordFrame is ignored)."
                                    )
                                else:
                                    _rollback_subtitle_import(
                                        timeline,
                                        appended,
                                        info,
                                        warnings,
                                        end_before=end_before,
                                        end_after=end_after_append,
                                        reason="; cue repositioning did not verify",
                                    )
                            else:
                                _rollback_subtitle_import(
                                    timeline,
                                    appended,
                                    info,
                                    warnings,
                                    end_before=end_before,
                                    end_after=end_after_append,
                                    reason="; Timeline.MoveItems failed",
                                )
                        elif extended:
                            _rollback_subtitle_import(
                                timeline,
                                appended,
                                info,
                                warnings,
                                end_before=end_before,
                                end_after=end_after_append,
                                reason="",
                            )
                        else:
                            info["srt_imported"] = True
                            info["timeline_extended"] = False
                            info["rolled_back"] = False
                            info["timeline_end_restored"] = True
                            info["cues_match"] = current_match
                            info["method"] = "media_pool_append"
                            info["note"] = (
                                "SRT imported onto the subtitle track via "
                                "MediaPool.AppendToTimeline(recordFrame=timeline start)."
                            )
                    else:
                        info["note"] = "media pool imported the SRT but timeline append returned no items"
                else:
                    info["note"] = "media pool import returned no items for SRT"
            except Exception as exc:
                warning = f"subtitle import failed: {type(exc).__name__}: {exc}"
                warnings.append(warning)
                info["note"] = warning
    after_attempt = _as_int(_safe_call(timeline, "GetTrackCount", "subtitle", default=0))
    if (include_track or subtitle_path is not None) and after_attempt <= 0:
        added = bool(_safe_call(timeline, "AddTrack", "subtitle", default=False))
        info["track_added"] = added
        if added:
            info["method"] = info["method"] or "add_track"
            if not info["note"]:
                info["note"] = "Added an empty subtitle track."
        else:
            warnings.append("could not add subtitle track")
    info["track_count_after"] = _as_int(
        _safe_call(timeline, "GetTrackCount", "subtitle", default=after_attempt)
    )
    info["timeline_end_after"] = _as_int(
        _safe_call(timeline, "GetEndFrame", default=timeline_end_before)
    )
    return info


TERMINAL_RENDER_STATUSES = (
    "Complete",
    "Failed",
    "Cancelled",
    "Background Render Cancelled",
    "Remote Render Cancelled",
)


def _safe_render_name(value: str, fallback: str = "tela_render") -> str:
    name = re.sub(r"[^\w .\-()]+", "_", str(value or "").strip()).strip(" .")
    return name[:80] or fallback


def _pick_render_format(
    project: Any, output_path: Path, requested: str | None, warnings: list[str]
) -> tuple[str, str]:
    formats = _safe_call(project, "GetRenderFormats", default={}) or {}
    if not isinstance(formats, dict):
        formats = {}
    requested = (requested or "").strip()
    if requested:
        for name, ext in formats.items():
            if requested.lower() in (
                str(name).lower(),
                str(ext).lower().lstrip("."),
            ):
                return str(name), str(ext).lstrip(".")
        warnings.append(
            f"render format {requested!r} is not in GetRenderFormats(); requesting it anyway"
        )
        return requested, requested.lstrip(".")
    suffix = output_path.suffix.lower().lstrip(".") if output_path.suffix else ""
    if suffix:
        for name, ext in formats.items():
            if str(ext).lower().lstrip(".") == suffix:
                return str(name), str(ext).lstrip(".")
    for name, ext in formats.items():
        if str(ext).lower().lstrip(".") == "mp4":
            return str(name), str(ext).lstrip(".")
    if formats:
        name = next(iter(formats))
        return str(name), str(formats[name]).lstrip(".")
    return "MP4", "mp4"


def _pick_render_codec(
    project: Any, fmt: str, requested: str | None, warnings: list[str]
) -> str:
    codecs = _safe_call(project, "GetRenderCodecs", fmt, default={}) or {}
    if not isinstance(codecs, dict):
        codecs = {}
    requested = (requested or "").strip()
    if requested:
        for desc, name in codecs.items():
            if requested.lower() in (str(desc).lower(), str(name).lower()):
                return str(name)
        warnings.append(
            f"render codec {requested!r} is not listed for format {fmt!r}; requesting it anyway"
        )
        return requested
    for _desc, name in codecs.items():
        if str(name).upper() == "H264":
            return str(name)
    for desc, name in codecs.items():
        if "264" in str(desc).lower():
            return str(name)
    for _desc, name in codecs.items():
        if str(name).upper() == "H265":
            return str(name)
    if codecs:
        return str(next(iter(codecs.values())))
    return ""


def render_timeline(
    project: Any,
    timeline: Any,
    *,
    output_path: str | Path,
    render_format: str | None = None,
    render_codec: str | None = None,
    render_mode: str = "single",
    subtitle_format: str | None = None,
    timeout: float = 600.0,
    poll_interval: float = 1.0,
    clock=time.monotonic,
    sleep=time.sleep,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Render ``timeline`` through Resolve's Project render API (best effort).

    Returns a structured ``render`` receipt section; never raises for API
    failures so the import receipt is still written.
    """

    warnings = warnings if warnings is not None else []
    timeline_name = str(_safe_call(timeline, "GetName", default="") or "timeline")
    raw_output = Path(output_path)
    is_dir = str(output_path).endswith(("/", "\\")) or (
        raw_output.suffix == "" or (raw_output.exists() and raw_output.is_dir())
    )
    if is_dir:
        target_dir = raw_output
        custom_name = _safe_render_name(timeline_name)
    else:
        target_dir = raw_output.parent
        custom_name = _safe_render_name(raw_output.stem)
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        warnings.append(f"could not create render directory: {exc}")
    result: dict[str, Any] = {
        "requested": True,
        "ok": False,
        "status": "failed",
        "job_id": None,
        "job_status": None,
        "completion_percentage": None,
        "format": None,
        "format_extension": None,
        "codec": None,
        "render_mode": render_mode,
        "subtitle_format": subtitle_format,
        "target_dir": str(target_dir),
        "custom_name": custom_name,
        "output_filename": None,
        "output_path": None,
        "output_size_bytes": None,
        "output_sha256": None,
        "files": [],
        "duration_sec": 0.0,
        "error": None,
    }
    started = clock()

    def _fail(code: str, message: str, *, status: str = "failed") -> dict[str, Any]:
        result["status"] = status
        result["error"] = {"code": code, "message": message}
        result["duration_sec"] = round(max(0.0, clock() - started), 2)
        warnings.append(f"render failed: {message}")
        return result

    _safe_call(project, "SetCurrentTimeline", timeline)
    fmt_name, fmt_ext = _pick_render_format(project, raw_output, render_format, warnings)
    codec_name = _pick_render_codec(project, fmt_name, render_codec, warnings)
    result["format"] = fmt_name
    result["format_extension"] = fmt_ext
    result["codec"] = codec_name
    set_fc = bool(
        _safe_call(
            project, "SetCurrentRenderFormatAndCodec", fmt_name, codec_name, default=False
        )
    )
    current_fc = _safe_call(project, "GetCurrentRenderFormatAndCodec", default=None)
    result["current_format_and_codec"] = current_fc if isinstance(current_fc, dict) else None
    if not set_fc:
        return _fail(
            "render_format_failed",
            f"SetCurrentRenderFormatAndCodec({fmt_name!r}, {codec_name!r}) failed",
        )
    mode_value = 1 if render_mode != "individual" else 0
    _safe_call(project, "SetCurrentRenderMode", mode_value)
    render_settings: dict[str, Any] = {
        "TargetDir": str(target_dir),
        "CustomName": custom_name,
        "ExportVideo": True,
        "ExportAudio": True,
        "SelectAllFrames": True,
    }
    if subtitle_format:
        render_settings["ExportSubtitle"] = True
        render_settings["SubtitleFormat"] = subtitle_format
    result["settings"] = dict(render_settings)
    if not bool(_safe_call(project, "SetRenderSettings", render_settings, default=False)):
        return _fail(
            "render_settings_failed",
            f"SetRenderSettings returned false for TargetDir={target_dir} CustomName={custom_name}",
        )
    job_id = _safe_call(project, "AddRenderJob", default=None)
    if not job_id:
        return _fail("render_job_failed", "AddRenderJob returned no job id")
    result["job_id"] = str(job_id)
    jobs = _safe_call(project, "GetRenderJobList", default=None)
    output_filename = None
    if isinstance(jobs, list):
        for job in jobs:
            if isinstance(job, dict) and str(job.get("JobId")) == str(job_id):
                output_filename = job.get("OutputFilename")
                result["job_info"] = {
                    key: job.get(key)
                    for key in (
                        "JobId",
                        "RenderJobName",
                        "TimelineName",
                        "OutputFilename",
                        "FormatWidth",
                        "FormatHeight",
                        "FrameRate",
                        "VideoFormat",
                        "VideoCodec",
                        "AudioCodec",
                        "RenderMode",
                    )
                    if key in job
                }
                break
    if not bool(_safe_call(project, "StartRendering", [job_id], default=False)):
        return _fail("render_start_failed", "StartRendering returned false")
    deadline = clock() + max(1.0, float(timeout))
    last_status: dict[str, Any] | None = None
    timed_out = False
    while True:
        status = _safe_call(project, "GetRenderJobStatus", job_id, default=None)
        last_status = status if isinstance(status, dict) else {}
        job_state = last_status.get("JobStatus")
        if job_state in TERMINAL_RENDER_STATUSES:
            break
        if clock() >= deadline:
            timed_out = True
            _safe_call(project, "StopRendering")
            break
        sleep(max(0.0, poll_interval))
    result["job_status"] = last_status
    result["completion_percentage"] = (
        last_status.get("CompletionPercentage") if isinstance(last_status, dict) else None
    )
    if output_filename is None:
        output_filename = f"{custom_name}.{fmt_ext}" if fmt_ext else custom_name
    result["output_filename"] = output_filename
    expected_path = target_dir / str(output_filename)
    files: list[dict[str, Any]] = []
    try:
        candidates = sorted(
            path
            for path in target_dir.glob(f"{custom_name}*")
            if path.is_file()
        )
    except OSError:
        candidates = []
    for path in candidates:
        try:
            files.append(
                {
                    "name": path.name,
                    "size": path.stat().st_size,
                    "sha256": sha256_file(path),
                    "path": str(path),
                }
            )
        except OSError:
            continue
    result["files"] = files
    result["file_count"] = len(files)
    matched = files[0] if files else None
    result["output_path"] = matched["path"] if matched else str(expected_path)
    if matched:
        result["output_filename"] = matched["name"]
        result["output_size_bytes"] = matched["size"]
        result["output_sha256"] = matched["sha256"]
    result["duration_sec"] = round(max(0.0, clock() - started), 2)
    job_state = (
        last_status.get("JobStatus") if isinstance(last_status, dict) else None
    )
    if timed_out:
        return _fail(
            "render_timeout",
            f"render job {job_id} did not finish within {timeout}s",
            status="timeout",
        )
    if job_state != "Complete":
        error_text = (
            last_status.get("Error") if isinstance(last_status, dict) else None
        )
        return _fail(
            "render_failed",
            f"render job {job_id} ended with status {job_state!r}"
            + (f": {error_text}" if error_text else ""),
        )
    if not matched or int(matched.get("size") or 0) <= 0:
        return _fail(
            "render_output_missing",
            f"render job {job_id} completed but no rendered file matching "
            f"{custom_name!r} was found in the target directory",
        )
    result["ok"] = True
    result["status"] = "complete"
    result["error"] = None
    return result


def import_into_resolve(
    resolve: Any,
    *,
    export_path: Path,
    fmt: str,
    project_name: str,
    timeline_name: str,
    subtitle_path: Path | None = None,
    include_subtitle_track: bool = False,
    expected_frames: int | None = None,
    export_project_path: Path | None = None,
    delete_project: bool = False,
    source_clips_path: Path | None = None,
    render: bool = False,
    render_output: str | Path | None = None,
    render_format: str | None = None,
    render_codec: str | None = None,
    render_mode: str = "single",
    render_subtitle_format: str | None = None,
    render_timeout: float = 600.0,
    render_poll_interval: float = 1.0,
    poll_clock=time.monotonic,
    poll_sleep=time.sleep,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Import ``export_path`` into Resolve and return receipt sections.

    Accepts any object implementing the Resolve scripting API surface used
    here, which lets tests drive a deterministic fake Resolve.
    """

    warnings = warnings if warnings is not None else []
    if not export_path.is_file():
        raise BridgeError(
            "export_missing",
            f"Export file does not exist: {export_path}",
            details={"export_path": str(export_path)},
        )
    if fmt not in ("fcpxml", "edl"):
        raise BridgeError("invalid_format", f"Unsupported export format: {fmt}")
    project_name = _validate_name(project_name, "project")
    timeline_name = _validate_name(timeline_name, "timeline")

    pm = _safe_call(resolve, "GetProjectManager", default=None)
    if pm is None:
        raise BridgeError(
            "resolve_not_running",
            "Resolve GetProjectManager() returned None",
            exit_code=2,
        )

    existing_projects = _safe_call(pm, "GetProjectListInCurrentFolder", default=[]) or []
    existing_projects = [str(name) for name in existing_projects]
    created = False
    if project_name in existing_projects:
        project = _safe_call(pm, "LoadProject", project_name, default=None)
    else:
        project = _safe_call(pm, "CreateProject", project_name, default=None)
        created = project is not None
        if project is None:
            project = _safe_call(pm, "LoadProject", project_name, default=None)
    if project is None:
        database = _safe_call(pm, "GetCurrentDatabase", default=None)
        database_mounted = bool(database)
        if database_mounted:
            create_hint = (
                "GUI / already running instances need "
                "Preferences > System > General > External scripting using = Local "
                "and an interactive desktop session; headless `Resolve.exe -nogui` "
                "supports project creation unattended."
            )
        else:
            create_hint = (
                "This Resolve instance has no project database mounted "
                "(ProjectManager.GetCurrentDatabase() returned None). A freshly "
                "launched GUI can stay in this state until the Project Manager "
                "window finishes loading; restart DaVinci Resolve (or complete the "
                "Project Manager / library selection in the GUI) and retry. "
                "External scripting still needs Preferences > System > General > "
                "External scripting using = Local; headless `Resolve.exe -nogui` "
                "supports project creation unattended."
            )
        raise BridgeError(
            "project_create_failed",
            f"Could not create or load Resolve project {project_name!r}",
            details={
                "project_name": project_name,
                "database_mounted": database_mounted,
                "hint": create_hint,
            },
        )
    actual_project_name = str(
        _safe_call(project, "GetName", default=project_name) or project_name
    )

    existing_timelines: list[str] = []
    timeline_count = _as_int(_safe_call(project, "GetTimelineCount", default=0))
    for index in range(1, timeline_count + 1):
        existing_timeline = _safe_call(project, "GetTimelineByIndex", index, default=None)
        if existing_timeline is not None:
            name = str(_safe_call(existing_timeline, "GetName", default="") or "")
            if name:
                existing_timelines.append(name)
    actual_timeline_name = _unique_name(timeline_name, existing_timelines)
    if actual_timeline_name != timeline_name:
        warnings.append(
            f"timeline {timeline_name!r} already existed; imported as {actual_timeline_name!r}"
        )

    media_pool = _safe_call(project, "GetMediaPool", default=None)
    if media_pool is None:
        raise BridgeError(
            "media_pool_unavailable",
            "Resolve Project.GetMediaPool() returned None",
            details={"project_name": project_name},
        )

    import_options: dict[str, Any] = {
        "timelineName": actual_timeline_name,
        "importSourceClips": True,
    }
    if source_clips_path is not None:
        import_options["sourceClipsPath"] = str(source_clips_path)
    try:
        timeline = media_pool.ImportTimelineFromFile(str(export_path), import_options)
    except Exception as exc:
        raise BridgeError(
            "import_failed",
            f"Resolve ImportTimelineFromFile failed: {type(exc).__name__}: {exc}",
            details={"export_path": str(export_path), "format": fmt},
        ) from exc
    if timeline is None:
        raise BridgeError(
            "import_failed",
            "Resolve ImportTimelineFromFile returned no timeline",
            details={"export_path": str(export_path), "format": fmt},
        )
    _safe_call(project, "SetCurrentTimeline", timeline)
    subtitle_info = _add_subtitle(
        media_pool,
        timeline,
        subtitle_path,
        include_track=include_subtitle_track,
        warnings=warnings,
    )
    timeline_info = _collect_timeline(timeline)
    if not timeline_info["name"]:
        timeline_info["name"] = actual_timeline_name
    duration_check = None
    if expected_frames is not None and expected_frames > 0:
        reported = timeline_info["reported_frames"]
        span = timeline_info["frame_span"]
        duration_check = {
            "expected_frames": int(expected_frames),
            "reported_frames": reported,
            "frame_span": span,
            "matches": abs(reported - int(expected_frames)) <= 1
            or abs(span - int(expected_frames)) <= 1,
        }
        if not duration_check["matches"]:
            warnings.append(
                "timeline frame count differs from export: "
                f"expected {expected_frames}, Resolve reported {reported} (span {span})"
            )
    media_pool_clips: list[str] = []
    root_folder = _safe_call(media_pool, "GetRootFolder", default=None)
    if root_folder is not None:
        clips = _safe_call(root_folder, "GetClipList", default=[]) or []
        media_pool_clips = [_item_name(clip) for clip in list(clips)[:64]]

    saved = bool(_safe_call(pm, "SaveProject", default=False))
    if not saved:
        saved = bool(_safe_call(project, "Save", default=False))
    if not saved:
        warnings.append("SaveProject() returned false")

    exported_project_path = None
    exported_project = None
    if export_project_path is not None:
        try:
            exported_project_path = str(export_project_path)
            exported_project = bool(
                _safe_call(pm, "ExportProject", project_name, exported_project_path, True)
            )
        except Exception as exc:
            exported_project = False
            warnings.append(f"ExportProject failed: {type(exc).__name__}: {exc}")

    render_info: dict[str, Any] = {"requested": False}
    if render:
        if render_output is None or str(render_output).strip() == "":
            render_path = export_path.parent / "render" / (
                f"{_safe_render_name(timeline_info['name'] or timeline_name)}.mp4"
            )
        else:
            render_path = Path(render_output)
        render_info = render_timeline(
            project,
            timeline,
            output_path=render_path,
            render_format=render_format,
            render_codec=render_codec,
            render_mode=render_mode,
            subtitle_format=render_subtitle_format,
            timeout=render_timeout,
            poll_interval=render_poll_interval,
            clock=poll_clock,
            sleep=poll_sleep,
            warnings=warnings,
        )

    deleted = False
    delete_verification = None
    delete_skipped_reason = None
    if delete_project:
        if not created:
            delete_skipped_reason = (
                "project already existed; delete_project only removes projects "
                "created by this bridge run"
            )
            warnings.append(delete_skipped_reason)
        elif actual_project_name != project_name:
            delete_skipped_reason = (
                f"created project name mismatch ({actual_project_name!r} != "
                f"{project_name!r}); delete_project skipped"
            )
            warnings.append(delete_skipped_reason)
        else:
            # ProjectManager.CloseProject(project) takes the Project object;
            # without closing it first, DeleteProject fails on the currently
            # open project in GUI builds.
            closed = bool(_safe_call(pm, "CloseProject", project, default=False))
            if not closed:
                warnings.append(f"CloseProject({project_name!r}) returned false")
            deleted = bool(_safe_call(pm, "DeleteProject", project_name, default=False))
            if deleted:
                delete_verification = "delete_api"
            if not deleted:
                # Some GUI builds report false while still deleting the
                # project (or refuse to delete the currently open project).
                # Only trust a real folder listing, and only when the closed
                # project is no longer the current project; a failed or
                # unavailable listing must never be read as "deleted".
                listing = _safe_call(pm, "GetProjectListInCurrentFolder", default=_NO_RESULT)
                if isinstance(listing, (list, tuple)):
                    remaining = [str(name) for name in listing]
                    if project_name in remaining:
                        delete_verification = "still_listed"
                    else:
                        current = _safe_call(pm, "GetCurrentProject", default=_NO_RESULT)
                        if current is _NO_RESULT:
                            delete_verification = "unavailable"
                        elif current is None:
                            deleted = True
                            delete_verification = "folder_listing"
                        else:
                            current_name = _safe_call(
                                current, "GetName", default=_NO_RESULT
                            )
                            if current_name is _NO_RESULT:
                                delete_verification = "unavailable"
                            elif str(current_name) == project_name:
                                delete_verification = "still_current"
                            else:
                                deleted = True
                                delete_verification = "folder_listing"
                else:
                    delete_verification = "unavailable"
            if not deleted:
                warnings.append(
                    f"DeleteProject({project_name!r}) returned false; GUI "
                    "instances cannot delete the currently open project — close "
                    "it in the Project Manager window or delete it from a "
                    "headless (-nogui) instance"
                )

    return {
        "project": {
            "name": project_name,
            "created": created,
            "saved": saved,
            "exported": exported_project,
            "export_path": exported_project_path,
            "deleted": deleted,
            "delete_verification": delete_verification,
            "delete_skipped_reason": delete_skipped_reason,
        },
        "timeline": timeline_info,
        "subtitles": subtitle_info,
        "media_pool": {"clip_count": len(media_pool_clips), "clips": media_pool_clips},
        "render": render_info,
        "verification": {"expected_frames": expected_frames, "duration": duration_check},
    }


def _resolve_version(resolve: Any) -> str | None:
    version = _safe_call(resolve, "GetVersionString", default=None)
    return str(version) if version is not None else None


def _probe_resolve(resolve: Any) -> dict[str, Any]:
    pm = _safe_call(resolve, "GetProjectManager", default=None)
    current = _safe_call(pm, "GetCurrentProject", default=None) if pm is not None else None
    return {
        "version": _resolve_version(resolve),
        "project_manager": pm is not None,
        "current_project": (
            _safe_call(current, "GetName", default=None) if current is not None else None
        ),
    }


def _failure_receipt(
    code: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
    export_path: Path | None = None,
    fmt: str | None = None,
    project_name: str | None = None,
    timeline_name: str | None = None,
) -> dict[str, Any]:
    export_info = None
    if export_path is not None and export_path.is_file():
        export_info = {
            "path": str(export_path),
            "format": fmt,
            "sha256": sha256_file(export_path),
            "size_bytes": export_path.stat().st_size,
        }
    return {
        "schema": SCHEMA,
        "ok": False,
        "verified": False,
        "subtitles_imported": False,
        "status": "failed",
        "generated_at": now_iso(),
        "resolve": None,
        "export": export_info,
        "project": {"name": project_name} if project_name else None,
        "timeline": {"name": timeline_name} if timeline_name else None,
        "subtitles": None,
        "media_pool": None,
        "verification": None,
        "warnings": [],
        "error": {"code": code, "message": message, "details": details or {}},
    }


def run_bridge(
    *,
    export_path: str | Path,
    fmt: str | None = None,
    project_name: str,
    timeline_name: str,
    subtitle_path: str | Path | None = None,
    include_subtitle_track: bool = False,
    expected_frames: int | None = None,
    export_project_path: str | Path | None = None,
    delete_project: bool = False,
    source_clips_path: str | Path | None = None,
    render: bool = False,
    render_output: str | Path | None = None,
    render_format: str | None = None,
    render_codec: str | None = None,
    render_mode: str = "single",
    render_subtitle_format: str | None = None,
    render_timeout: float = 600.0,
    render_poll_interval: float = 1.0,
    resolve: Any | None = None,
    api_module: Any | None = None,
    install_dir: str | Path | None = None,
    script_api: str | Path | None = None,
    script_lib: str | Path | None = None,
    launch_nogui: bool = False,
    launch_gui: bool = False,
    stop_resolve: bool = False,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    env: dict[str, str] | None = None,
    popen=None,
    sleep=time.sleep,
    clock=time.monotonic,
) -> dict[str, Any]:
    """Run the bridge and always return a receipt dict (``ok`` true/false)."""

    export_file = Path(export_path)
    if fmt is None:
        suffix = export_file.suffix.lower()
        fmt = "fcpxml" if suffix == ".fcpxml" else "edl" if suffix == ".edl" else suffix.lstrip(".")
    sub_file = Path(subtitle_path) if subtitle_path else None
    project_export_prefix = None
    if export_project_path is not None:
        project_export_prefix = str(export_project_path)
    started = clock()
    warnings: list[str] = []
    launched_proc = None
    if fmt not in ("fcpxml", "edl"):
        return _failure_receipt(
            "invalid_format",
            f"Unsupported export format: {fmt}",
            export_path=export_file,
            fmt=fmt,
            project_name=project_name,
            timeline_name=timeline_name,
        )
    if not export_file.is_file():
        return _failure_receipt(
            "export_missing",
            f"Export file does not exist: {export_file}",
            details={"export_path": str(export_file)},
            export_path=export_file,
            fmt=fmt,
            project_name=project_name,
            timeline_name=timeline_name,
        )
    try:
        project_name = _validate_name(project_name, "project")
        timeline_name = _validate_name(timeline_name, "timeline")
    except BridgeError as exc:
        return _failure_receipt(
            exc.code,
            exc.message,
            details=exc.details,
            export_path=export_file,
            fmt=fmt,
            project_name=project_name,
            timeline_name=timeline_name,
        )
    script_env = build_script_env(
        detect_install_dir(install_dir, env),
        script_api=script_api,
        script_lib=script_lib,
        env=env,
    )
    try:
        if launch_nogui and launch_gui:
            raise BridgeError(
                "invalid_args",
                "launch_nogui and launch_gui are mutually exclusive",
                details={
                    "hint": "pick one launch mode, or omit both to connect to an already running instance"
                },
            )
        resolved = resolve
        if resolved is None:
            module = api_module
            if launch_nogui or launch_gui:
                installed = detect_install_dir(install_dir, env)
                if installed is None:
                    raise BridgeError(
                        "resolve_not_installed",
                        "DaVinci Resolve installation was not found; cannot launch "
                        + ("-nogui" if launch_nogui else "GUI"),
                        details={
                            "hint": "Set TELA_RESOLVE_INSTALL_DIR to the Resolve installation folder."
                        },
                        exit_code=2,
                    )
                if module is None:
                    try:
                        module = load_resolve_module(script_env)
                    except Exception:
                        module = None
                # Reuse an already running instance before spawning a new one.
                existing = connect_resolve(module) if module is not None else None
                if existing is not None:
                    resolved = existing
                else:
                    if launch_nogui:
                        launched_proc = launch_resolve_nogui(
                            installed, script_env, popen=popen
                        )
                    else:
                        launched_proc = launch_resolve_gui(
                            installed, script_env, popen=popen
                        )
                    if module is None:
                        module = load_resolve_module(script_env)
            elif module is None:
                try:
                    module = load_resolve_module(script_env)
                except Exception as exc:
                    raise BridgeError(
                        "resolve_script_api_missing",
                        "Could not import DaVinciResolveScript: "
                        f"{type(exc).__name__}: {exc}",
                        details={
                            "resolve_script_api": script_env.get("RESOLVE_SCRIPT_API"),
                            "resolve_script_lib": script_env.get("RESOLVE_SCRIPT_LIB"),
                            "hint": (
                                "Install DaVinci Resolve Studio (or Resolve 21.1+), or set "
                                "RESOLVE_SCRIPT_API/RESOLVE_SCRIPT_LIB/PYTHONPATH. "
                                + external_scripting_hint()
                            ),
                            "external_scripting": detect_external_scripting(env),
                        },
                        exit_code=2,
                    ) from exc
            if resolved is None:
                resolved, connect_wait = wait_for_resolve(
                    api_module=module,
                    timeout=connect_timeout,
                    clock=clock,
                    sleep=sleep,
                    external_scripting=detect_external_scripting(env),
                )
        else:
            connect_wait = 0.0
        if launched_proc is not None and launch_nogui:
            connection_mode = "launched_nogui"
        elif launched_proc is not None and launch_gui:
            connection_mode = "launched_gui"
        else:
            connection_mode = "existing"
        resolve_info = {
            **_probe_resolve(resolved),
            "launch_nogui": bool(launch_nogui and launched_proc is not None),
            "launch_gui": bool(launch_gui and launched_proc is not None),
            "connection_mode": connection_mode,
            "connect_wait_sec": round(connect_wait, 2),
            "install_dir": str(detect_install_dir(install_dir, env))
            if detect_install_dir(install_dir, env) is not None
            else None,
        }
        sections = import_into_resolve(
            resolved,
            export_path=export_file,
            fmt=fmt,
            project_name=project_name,
            timeline_name=timeline_name,
            subtitle_path=sub_file,
            include_subtitle_track=include_subtitle_track,
            expected_frames=expected_frames,
            export_project_path=Path(project_export_prefix) if project_export_prefix else None,
            delete_project=delete_project,
            source_clips_path=Path(source_clips_path) if source_clips_path else None,
            render=render,
            render_output=render_output,
            render_format=render_format,
            render_codec=render_codec,
            render_mode=render_mode,
            render_subtitle_format=render_subtitle_format,
            render_timeout=render_timeout,
            render_poll_interval=render_poll_interval,
            poll_clock=clock,
            poll_sleep=sleep,
            warnings=warnings,
        )
        subtitles = sections["subtitles"]
        render_info = sections.get("render") or {"requested": False}
        verification = dict(sections["verification"])
        duration = verification.get("duration") or {}
        expected_provided = expected_frames is not None and int(expected_frames) > 0
        frame_ok = bool(expected_provided and duration.get("matches"))
        saved_ok = bool(sections["project"].get("saved"))
        if not expected_provided:
            warnings.append(
                "expected_frames not provided; bridge push cannot be verified"
            )
        elif not frame_ok and not any(
            "timeline frame count differs" in warning for warning in warnings
        ):
            warnings.append("timeline frame count differs from export")
        if not saved_ok and not any(
            "SaveProject() returned false" in warning for warning in warnings
        ):
            warnings.append("SaveProject() returned false")
        if not subtitles.get("requested"):
            subtitle_ok = True
        elif sub_file is not None:
            if subtitles.get("srt_imported"):
                subtitle_ok = True
            elif subtitles.get("timeline_extended"):
                subtitle_ok = (
                    bool(subtitles.get("rolled_back"))
                    and bool(subtitles.get("timeline_end_restored"))
                    and _as_int(subtitles.get("track_count_after")) >= 1
                )
            else:
                subtitle_ok = bool(subtitles.get("srt_imported"))
        else:
            subtitle_ok = _as_int(subtitles.get("track_count_after")) >= 1
        if not subtitle_ok and not any("subtitle" in warning for warning in warnings):
            warnings.append("subtitle track/import verification failed")
        subtitles_imported = bool(subtitles.get("srt_imported"))
        subtitles_content_imported = True if sub_file is None else subtitles_imported
        if sub_file is not None and not subtitles_content_imported:
            if not any("subtitle content" in warning for warning in warnings):
                warnings.append(
                    "subtitle content was not imported into Resolve; "
                    "only an empty subtitle track was left"
                )
        render_ok = True
        if render_info.get("requested"):
            render_ok = bool(render_info.get("ok"))
            if not render_ok:
                render_error = (render_info.get("error") or {}).get("message") or (
                    "render did not complete"
                )
                if not any("render failed" in warning for warning in warnings):
                    warnings.append(f"render failed: {render_error}")
        checks = {
            "expected_frames_provided": expected_provided,
            "frame_count_matches": frame_ok,
            "project_saved": saved_ok,
            "subtitle_import_ok": subtitle_ok,
            "subtitles_content_imported": subtitles_content_imported,
        }
        if render_info.get("requested"):
            checks["render_ok"] = render_ok
        verified = bool(
            frame_ok
            and saved_ok
            and subtitle_ok
            and subtitles_content_imported
            and render_ok
        )
        verification["expected_frames_provided"] = expected_provided
        verification["checks"] = checks
        verification["verified"] = verified
        return {
            "schema": SCHEMA,
            "ok": True,
            "verified": verified,
            "subtitles_imported": subtitles_imported,
            "status": "pushed" if verified else "pushed_unverified",
            "generated_at": now_iso(),
            "duration_sec": round(max(0.0, clock() - started), 2),
            "resolve": resolve_info,
            "export": {
                "path": str(export_file),
                "format": fmt,
                "sha256": sha256_file(export_file),
                "size_bytes": export_file.stat().st_size,
            },
            "project": sections["project"],
            "timeline": sections["timeline"],
            "subtitles": subtitles,
            "media_pool": sections["media_pool"],
            "render": render_info,
            "verification": verification,
            "warnings": warnings,
            "error": None,
        }
    except BridgeError as exc:
        receipt = _failure_receipt(
            exc.code,
            exc.message,
            details=exc.details,
            export_path=export_file,
            fmt=fmt,
            project_name=project_name,
            timeline_name=timeline_name,
        )
        receipt["duration_sec"] = round(max(0.0, clock() - started), 2)
        receipt["warnings"] = warnings
        return receipt
    except Exception as exc:  # pragma: no cover - defensive conversion
        receipt = _failure_receipt(
            "bridge_unexpected_error",
            f"{type(exc).__name__}: {exc}",
            export_path=export_file,
            fmt=fmt,
            project_name=project_name,
            timeline_name=timeline_name,
        )
        receipt["duration_sec"] = round(max(0.0, clock() - started), 2)
        receipt["warnings"] = warnings
        return receipt
    finally:
        if launched_proc is not None and stop_resolve:
            stop_process_tree(launched_proc)


def run_probe(
    *,
    install_dir: str | Path | None = None,
    script_api: str | Path | None = None,
    script_lib: str | Path | None = None,
    api_module: Any | None = None,
    resolve: Any | None = None,
    connect_timeout: float = 8.0,
    env: dict[str, str] | None = None,
    sleep=time.sleep,
    clock=time.monotonic,
) -> dict[str, Any]:
    """Connect to a running Resolve and report version/running status."""

    script_env = build_script_env(
        detect_install_dir(install_dir, env),
        script_api=script_api,
        script_lib=script_lib,
        env=env,
    )
    external_scripting = detect_external_scripting(env)
    try:
        if resolve is not None:
            info = _probe_resolve(resolve)
        else:
            module = api_module
            if module is None:
                try:
                    module = load_resolve_module(script_env)
                except Exception as exc:
                    return {
                        "schema": SCHEMA,
                        "ok": False,
                        "status": "probe_failed",
                        "generated_at": now_iso(),
                        "resolve": None,
                        "probe": _probe_env(script_env),
                        "external_scripting": external_scripting,
                        "error": {
                            "code": "resolve_script_api_missing",
                            "message": f"{type(exc).__name__}: {exc}",
                            "details": {
                                "hint": (
                                    "Install DaVinci Resolve Studio (or Resolve 21.1+), or set "
                                    "RESOLVE_SCRIPT_API/RESOLVE_SCRIPT_LIB/PYTHONPATH. "
                                    + external_scripting_hint()
                                ),
                                "external_scripting": external_scripting,
                            },
                        },
                    }
            resolved, _ = wait_for_resolve(
                api_module=module,
                timeout=connect_timeout,
                clock=clock,
                sleep=sleep,
                external_scripting=external_scripting,
            )
            info = _probe_resolve(resolved)
        return {
            "schema": SCHEMA,
            "ok": True,
            "status": "probe_ok",
            "generated_at": now_iso(),
            "resolve": info,
            "probe": _probe_env(script_env),
            "external_scripting": external_scripting,
            "error": None,
        }
    except BridgeError as exc:
        return {
            "schema": SCHEMA,
            "ok": False,
            "status": "probe_failed",
            "generated_at": now_iso(),
            "resolve": None,
            "probe": _probe_env(script_env),
            "external_scripting": external_scripting,
            "error": {"code": exc.code, "message": exc.message, "details": exc.details},
        }


def _probe_env(script_env: dict[str, str]) -> dict[str, Any]:
    install_dir = detect_install_dir(None, script_env)
    api = Path(script_env.get("RESOLVE_SCRIPT_API") or "")
    lib = Path(script_env.get("RESOLVE_SCRIPT_LIB") or "")
    return {
        "install_dir": str(install_dir) if install_dir else None,
        "install_found": install_dir is not None,
        "resolve_exe_present": bool(
            install_dir and find_resolve_executable(install_dir) is not None
        ),
        "fusionscript_present": bool(lib and lib.is_file()),
        "script_api_dir": str(api) if str(api) else None,
        "script_module_present": bool((api / "Modules" / "DaVinciResolveScript.py").is_file()),
        "resolve_python": resolve_python_executable(install_dir, script_env),
    }


def _default_project_name(export_path: Path) -> str:
    stem = export_path.stem.replace(" ", "_")
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    return f"tela_{stem[:48]}_{stamp}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Push a Tela Studio FCPXML/EDL export into DaVinci Resolve."
    )
    parser.add_argument("--probe", action="store_true", help="Only probe Resolve scripting connectivity.")
    parser.add_argument("--export", help="FCPXML/EDL file exported by Tela Studio.")
    parser.add_argument("--format", choices=["fcpxml", "edl"], default=None)
    parser.add_argument("--project", dest="project_name", default=None)
    parser.add_argument("--timeline", dest="timeline_name", default=None)
    parser.add_argument("--subtitle", dest="subtitle_path", default=None)
    parser.add_argument(
        "--include-subtitle-track",
        action="store_true",
        help="Add an empty subtitle track even when no SRT is supplied.",
    )
    parser.add_argument("--expected-frames", type=int, default=None)
    parser.add_argument("--export-project", default=None, help="Also export project (.drp) here.")
    parser.add_argument("--delete-project", action="store_true")
    parser.add_argument("--source-clips-path", default=None)
    parser.add_argument("--resolve-install-dir", default=None)
    parser.add_argument("--resolve-script-api", default=None)
    parser.add_argument("--resolve-script-lib", default=None)
    parser.add_argument("--launch-nogui", action="store_true")
    parser.add_argument(
        "--launch-gui",
        action="store_true",
        help="Launch DaVinci Resolve with its GUI when no instance is running.",
    )
    parser.add_argument("--stop-resolve", action="store_true")
    parser.add_argument("--connect-timeout", type=float, default=DEFAULT_CONNECT_TIMEOUT)
    parser.add_argument("--receipt", default=None, help="Write the JSON receipt to this path.")
    parser.add_argument(
        "--render",
        action="store_true",
        help="Render the imported timeline through Resolve's Project render API.",
    )
    parser.add_argument(
        "--render-output",
        default=None,
        help="Output file (or directory) for --render; defaults to <export dir>/render/<timeline>.mp4.",
    )
    parser.add_argument("--render-format", default=None, help="Resolve render format name (e.g. MP4).")
    parser.add_argument("--render-codec", default=None, help="Resolve render codec name (e.g. H264).")
    parser.add_argument(
        "--render-mode",
        choices=["single", "individual"],
        default="single",
    )
    parser.add_argument(
        "--render-subtitle-format",
        choices=["BurnIn", "EmbeddedCaptions", "SeparateFile"],
        default=None,
    )
    parser.add_argument("--render-timeout", type=float, default=600.0)
    parser.add_argument("--render-poll-interval", type=float, default=1.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.probe:
        receipt = run_probe(
            install_dir=args.resolve_install_dir,
            script_api=args.resolve_script_api,
            script_lib=args.resolve_script_lib,
            connect_timeout=min(args.connect_timeout, 15.0),
        )
    else:
        if not args.export:
            parser.error("--export is required unless --probe is used")
        export_path = Path(args.export)
        fmt = args.format
        if fmt is None:
            suffix = export_path.suffix.lower()
            fmt = "fcpxml" if suffix == ".fcpxml" else "edl" if suffix == ".edl" else "fcpxml"
        project_name = args.project_name or _default_project_name(export_path)
        timeline_name = args.timeline_name or export_path.stem
        receipt = run_bridge(
            export_path=export_path,
            fmt=fmt,
            project_name=project_name,
            timeline_name=timeline_name,
            subtitle_path=args.subtitle_path,
            include_subtitle_track=args.include_subtitle_track,
            expected_frames=args.expected_frames,
            export_project_path=args.export_project,
            delete_project=args.delete_project,
            source_clips_path=args.source_clips_path,
            render=args.render,
            render_output=args.render_output,
            render_format=args.render_format,
            render_codec=args.render_codec,
            render_mode=args.render_mode,
            render_subtitle_format=args.render_subtitle_format,
            render_timeout=args.render_timeout,
            render_poll_interval=args.render_poll_interval,
            install_dir=args.resolve_install_dir,
            script_api=args.resolve_script_api,
            script_lib=args.resolve_script_lib,
            launch_nogui=args.launch_nogui,
            launch_gui=args.launch_gui,
            stop_resolve=args.stop_resolve,
            connect_timeout=args.connect_timeout,
        )
    if args.receipt:
        target = Path(args.receipt)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf8",
        )
    print(json.dumps(receipt, ensure_ascii=False, sort_keys=True))
    if receipt.get("ok"):
        return 0
    error = receipt.get("error") or {}
    code = error.get("code") or "bridge_failed"
    return 2 if code in ("resolve_not_running", "resolve_not_installed", "resolve_script_api_missing") else 1


if __name__ == "__main__":  # pragma: no cover - CLI entry
    raise SystemExit(main())
