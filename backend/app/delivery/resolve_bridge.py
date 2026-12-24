"""DaVinci Resolve bridge: availability probe, runner and receipt lookup.

The Delivery API exports a frozen cut as FCPXML/EDL
(:mod:`app.delivery.resolve_export`).  This module pushes that export into a
local DaVinci Resolve instance by invoking ``scripts/resolve/resolve_bridge.py``
(Resolve's Python scripting API) and records the JSON receipt as a delivery
artifact.

Availability is truthful: when Resolve is not installed/configured on the host
the bridge reports ``available_needs_resolve`` instead of claiming a verified
push.  Resolve is never required by the test suite; tests inject a fake runner
and the bridge script itself can be driven with a fake Resolve object.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import tempfile
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..core.config import (
    Settings,
    adapter_float,
    adapter_setting,
)
from ..core.errors import Error
from ..core.guards import build_env
from ..jobs.subprocess_runner import ProcessResult, run_process
from .repo import artifact_row_to_dict, artifact_url, list_artifact_rows

BRIDGE_STATUS_AVAILABLE = "available"
BRIDGE_STATUS_NEEDS_RESOLVE = "available_needs_resolve"
BRIDGE_STATUS_UNAVAILABLE = "unavailable"
BRIDGE_SCRIPT_RELATIVE = Path("scripts") / "resolve" / "resolve_bridge.py"
RECEIPT_ARTIFACT_KIND = "resolve_bridge_receipt"
RECEIPT_SCHEMA = "tela.resolve_bridge.receipt.v1"
EXTERNAL_SCRIPTING_PREFERENCE = (
    "Preferences > System > General > External scripting using"
)
_EXTERNAL_SCRIPT_RE = re.compile(
    r"external[\s_.-]*script(?:ing)?[^\n\r:=]{0,48}[:=]\s*['\"]?(none|local|network)",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
_UNAVAILABLE_CODES = {
    "resolve_not_running",
    "resolve_not_installed",
    "resolve_script_api_missing",
    "resolve_script_missing",
    "resolve_restart_required",
}
_BRIDGE_LOCKS: dict[str, threading.Lock] = {}
_BRIDGE_LOCKS_GUARD = threading.Lock()


def _repo_root() -> Path:
    # backend/app/delivery/resolve_bridge.py -> repository root
    return Path(__file__).resolve().parents[3]


def resolve_bridge_script_path(settings: Settings | None = None) -> Path:
    configured = adapter_setting(settings, "TELA_RESOLVE_BRIDGE_SCRIPT")
    if configured:
        return Path(configured).expanduser()
    return _repo_root() / BRIDGE_SCRIPT_RELATIVE


def _candidate_install_dirs(settings: Settings | None = None) -> list[Path]:
    candidates: list[Path] = []
    env_dir = adapter_setting(settings, "TELA_RESOLVE_INSTALL_DIR")
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    if os.name == "nt":
        for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env_name)
            if base:
                candidates.append(
                    Path(base) / "Blackmagic Design" / "DaVinci Resolve"
                )
        candidates.extend(
            [
                Path(r"C:\Program Files\Blackmagic Design\DaVinci Resolve"),
                Path(r"C:\Program Files (x86)\Blackmagic Design\DaVinci Resolve"),
            ]
        )
        # Resolve may also be installed on a secondary drive (e.g. <drive>:\app\...);
        # scan fixed drives in addition to Program Files.
        drives = (
            list(os.listdrives())
            if hasattr(os, "listdrives")
            else [f"{letter}:\\" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
        )
        for drive in drives:
            candidates.append(
                Path(drive) / "app" / "Blackmagic Design" / "DaVinci Resolve"
            )
    elif sys.platform == "darwin":
        candidates.append(
            Path("/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents")
        )
    else:
        candidates.append(Path("/opt/resolve"))
    return candidates


@lru_cache(maxsize=16)
def _cached_install_probe(candidates: tuple[str, ...]) -> str | None:
    for raw in candidates:
        candidate = Path(raw)
        if _looks_like_install(candidate):
            return raw
    return None


def _looks_like_install(path: Path) -> bool:
    try:
        if not path.is_dir():
            return False
    except OSError:
        return False
    markers = (
        "Resolve.exe",
        "fusionscript.dll",
        "fusionscript.so",
        "DaVinci Resolve.app",
    )
    return any((path / marker).exists() for marker in markers)


def detect_resolve_install(settings: Settings | None = None) -> Path | None:
    env_dir = adapter_setting(settings, "TELA_RESOLVE_INSTALL_DIR")
    if env_dir:
        candidate = Path(env_dir).expanduser()
        if _looks_like_install(candidate):
            return candidate
    candidates = tuple(str(path) for path in _candidate_install_dirs(settings))
    found = _cached_install_probe(candidates)
    return Path(found) if found is not None else None


def resolve_script_api_path(settings: Settings | None = None) -> Path:
    configured = adapter_setting(settings, "RESOLVE_SCRIPT_API")
    if configured:
        return Path(configured).expanduser()
    if os.name == "nt":
        program_data = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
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


def resolve_script_lib_path(
    settings: Settings | None = None, install_dir: Path | None = None
) -> Path | None:
    configured = adapter_setting(settings, "RESOLVE_SCRIPT_LIB")
    if configured:
        return Path(configured).expanduser()
    if install_dir is None:
        return None
    if sys.platform == "darwin":
        return install_dir / "Libraries" / "Fusion" / "fusionscript.so"
    filename = "fusionscript.dll" if os.name == "nt" else "fusionscript.so"
    return install_dir / filename


def resolve_python_path(
    settings: Settings | None = None, install_dir: Path | None = None
) -> tuple[str, bool]:
    configured = adapter_setting(settings, "TELA_RESOLVE_PYTHON")
    if configured:
        path = Path(configured).expanduser()
        return str(path), path.is_file()
    if install_dir is not None:
        if os.name == "nt":
            candidates = [
                install_dir / "ResolvePython" / "ResolvePython.exe",
                install_dir / "ResolvePython" / "ResolvePython",
            ]
        else:
            candidates = [install_dir / "ResolvePython" / "ResolvePython"]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate), True
    return sys.executable, Path(sys.executable).is_file()


def external_scripting_config_candidates(
    env: dict[str, str] | None = None,
) -> list[Path]:
    """Read-only candidate locations of Resolve's preference files."""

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
    settings: Settings | None = None, *, env: dict[str, str] | None = None
) -> dict[str, Any]:
    """Best-effort read of Resolve's ``External scripting using`` preference.

    Resolve 21.2 on Windows does not persist the value in a readable text
    config on a fresh install, so ``detected`` may honestly be ``"unknown"``.
    The accompanying note/hint still names the exact UI setting to verify for
    GUI / already-running instance scripting.  Operators can override with
    ``TELA_RESOLVE_EXTERNAL_SCRIPTING`` (``none`` / ``local`` / ``network``).
    """

    source = os.environ if env is None else env
    configured = adapter_setting(settings, "TELA_RESOLVE_EXTERNAL_SCRIPTING")
    override = (configured if configured is not None else source.get("TELA_RESOLVE_EXTERNAL_SCRIPTING") or "").strip().lower()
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
                "TELA_RESOLVE_EXTERNAL_SCRIPTING."
            ),
        }
    for path in external_scripting_config_candidates(source):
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


def resolve_bridge_status(
    settings: Settings | None = None, *, detailed: bool = False
) -> dict[str, Any]:
    """Describe whether the bridge can run on this host (no network/process)."""

    script_path = resolve_bridge_script_path(settings)
    script_exists = script_path.is_file()
    install_dir = detect_resolve_install(settings)
    python_exe, python_exists = resolve_python_path(settings, install_dir)
    script_api = resolve_script_api_path(settings)
    script_lib = resolve_script_lib_path(settings, install_dir)
    command_configured = bool(adapter_setting(settings, "TELA_RESOLVE_BRIDGE_CMD"))
    module_present = (script_api / "Modules" / "DaVinciResolveScript.py").is_file()
    lib_present = bool(script_lib and script_lib.is_file())
    launch_supported = bool(install_dir is not None)
    available = script_exists and (
        command_configured
        or (install_dir is not None and (python_exists or module_present or lib_present))
    )
    if not script_exists:
        status = BRIDGE_STATUS_UNAVAILABLE
        note = (
            f"Resolve bridge script is missing ({script_path}); FCPXML/EDL export and "
            "readback validation remain available."
        )
    elif available:
        status = BRIDGE_STATUS_AVAILABLE
        note = (
            "Resolve Bridge is available on this host: POST /api/v1/episodes/{ep}/"
            "resolve-bridge pushes the FCPXML/EDL export into DaVinci Resolve and "
            "records a receipt. GUI / already-running instances require Preferences "
            "> System > General > External scripting using = Local."
        )
    else:
        status = BRIDGE_STATUS_NEEDS_RESOLVE
        note = (
            "Resolve Bridge is implemented (scripts/resolve/resolve_bridge.py) but "
            "DaVinci Resolve scripting is not installed/configured on this host; set "
            "TELA_RESOLVE_INSTALL_DIR (or RESOLVE_SCRIPT_API/RESOLVE_SCRIPT_LIB/"
            "TELA_RESOLVE_PYTHON, or TELA_RESOLVE_BRIDGE_CMD) on the Resolve host. "
            "FCPXML/EDL export + readback validation work without Resolve. For a GUI "
            "/ already running instance set Preferences > System > General > "
            "External scripting using = Local."
        )
    public = {
        "status": status,
        "note": note,
        "script": BRIDGE_SCRIPT_RELATIVE.as_posix(),
        "installed": install_dir is not None,
        "external_scripting": detect_external_scripting(settings),
    }
    if not detailed:
        return public
    return {
        **public,
        "script_path": str(script_path),
        "script_exists": script_exists,
        "install_dir": str(install_dir) if install_dir is not None else None,
        "resolve_python": python_exe,
        "resolve_python_exists": python_exists,
        "script_api": str(script_api),
        "script_api_module_present": module_present,
        "script_lib": str(script_lib) if script_lib is not None else None,
        "fusionscript_present": lib_present,
        "command_configured": command_configured,
        "launch_nogui_supported": launch_supported,
    }


def latest_bridge_receipt(
    db,
    episode_id: str,
    *,
    cut_id: str | None = None,
    cut_version: int | None = None,
    fmt: str | None = None,
    export_sha256: str | None = None,
) -> dict[str, Any] | None:
    """Return the newest recorded bridge receipt artifact (or ``None``)."""

    rows = list_artifact_rows(db, episode_id, kinds=(RECEIPT_ARTIFACT_KIND,))
    for row in rows:
        item = artifact_row_to_dict(row)
        metadata = item.get("metadata") or {}
        if cut_id is not None and metadata.get("cut_id") != cut_id:
            continue
        if cut_version is not None and int(metadata.get("cut_version") or 0) != int(cut_version):
            continue
        if fmt is not None and metadata.get("format") != fmt:
            continue
        if export_sha256 is not None and metadata.get("export_sha256") != export_sha256:
            continue
        receipt = metadata.get("receipt")
        receipt = receipt if isinstance(receipt, dict) else None
        verification = (receipt or {}).get("verification") or {}
        if "verified" in metadata:
            verified = bool(metadata.get("verified"))
        else:
            verified = bool(
                isinstance(verification, dict) and verification.get("verified")
            )
        verified = verified and bool(metadata.get("ok"))
        project = metadata.get("project") if isinstance(metadata.get("project"), dict) else {}
        timeline = (
            metadata.get("timeline") if isinstance(metadata.get("timeline"), dict) else {}
        )
        summary = {
            "artifact_id": item["id"],
            "url": artifact_url(episode_id, item["id"]),
            "sha256": item.get("sha256"),
            "size_bytes": item.get("size_bytes"),
            "version": item.get("version"),
            "format": metadata.get("format"),
            "cut_id": metadata.get("cut_id"),
            "cut_version": metadata.get("cut_version"),
            "export_sha256": metadata.get("export_sha256"),
            "status": metadata.get("bridge_status"),
            "ok": bool(metadata.get("ok")),
            "verified": verified,
            "project_name": project.get("name"),
            "timeline_name": timeline.get("name"),
            "reported_frames": timeline.get("reported_frames"),
            "track_counts": timeline.get("track_counts"),
            "warnings_count": len((receipt or {}).get("warnings") or []),
            "generated_at": metadata.get("generated_at"),
        }
        return summary
    return None


def resolve_bridge_block(
    settings: Settings | None,
    db,
    episode_id: str,
    *,
    cut_id: str | None = None,
    cut_version: int | None = None,
    fmt: str | None = None,
    export_sha256: str | None = None,
    require_export_sha: bool = False,
) -> dict[str, Any]:
    """Availability + last receipt block embedded in resolve-export/deliver."""

    status = resolve_bridge_status(settings)
    if require_export_sha and export_sha256 is None:
        last = latest_bridge_receipt(
            db,
            episode_id,
            cut_id=cut_id,
            cut_version=cut_version,
            fmt=fmt,
        )
        if last is not None:
            last["verified"] = False
            last["export_sha256_matches"] = False
    else:
        last = latest_bridge_receipt(
            db,
            episode_id,
            cut_id=cut_id,
            cut_version=cut_version,
            fmt=fmt,
            export_sha256=export_sha256,
        )
        if last is not None:
            last["export_sha256_matches"] = True
    status["last_receipt"] = last
    status["verified"] = bool(
        last and last.get("verified") and last.get("export_sha256_matches", True)
    )
    return status


def bridge_lock_for(settings: Settings | None) -> threading.Lock:
    """Return the process-local Resolve bridge lock for this data_root."""

    root = (
        str(Path(settings.data_root).resolve())
        if settings is not None
        else "default"
    )
    with _BRIDGE_LOCKS_GUARD:
        lock = _BRIDGE_LOCKS.get(root)
        if lock is None:
            lock = threading.Lock()
            _BRIDGE_LOCKS[root] = lock
        return lock


class BridgeLockHandle:
    """Held process + cross-process file lock for a Resolve bridge run."""

    def __init__(self, thread_lock: threading.Lock, fd: int | None):
        self._thread_lock = thread_lock
        self._fd = fd
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            if self._fd is not None:
                if os.name == "nt":
                    try:
                        import msvcrt

                        os.lseek(self._fd, 0, os.SEEK_SET)
                        msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
                else:
                    try:
                        import fcntl

                        fcntl.flock(self._fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                try:
                    os.close(self._fd)
                except OSError:
                    pass
        finally:
            try:
                self._thread_lock.release()
            except RuntimeError:
                pass


def _bridge_lock_file(settings: Settings | None) -> Path:
    if settings is not None:
        root = Path(settings.data_root).resolve()
    else:
        root = Path(tempfile.gettempdir()) / "tela-resolve-bridge"
    path = root / "temp" / "resolve-bridge" / "bridge.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def try_acquire_bridge_lock(settings: Settings | None) -> BridgeLockHandle | None:
    """Acquire the process + data_root file lock; return None when busy."""

    thread_lock = bridge_lock_for(settings)
    if not thread_lock.acquire(blocking=False):
        return None
    path = _bridge_lock_file(settings)
    fd: int | None = None
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        if os.name == "nt":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return BridgeLockHandle(thread_lock, fd)
    except OSError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        thread_lock.release()
        return None


def _tokenize_command(raw: str) -> list[str]:
    text = raw.strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, list) and parsed and all(isinstance(item, str) for item in parsed):
            return list(parsed)
    if os.name == "nt":
        parts = shlex.split(text, posix=False)
        return [
            part[1:-1]
            if len(part) >= 2 and part[0] == part[-1] and part[0] in ("'", '"')
            else part
            for part in parts
        ]
    return shlex.split(text)


def default_project_name(
    episode_id: str,
    cut_id: str,
    cut_version: int,
    fmt: str,
) -> str:
    safe_ep = re.sub(r"[^A-Za-z0-9_-]+", "_", episode_id)[:40] or "episode"
    safe_cut = re.sub(r"[^A-Za-z0-9_-]+", "_", cut_id)[:40] or "cut"
    return f"tela_{safe_ep}_{safe_cut}_v{cut_version}_{fmt}"


def _build_command_and_env(
    settings: Settings,
    *,
    export_path: Path,
    fmt: str,
    project_name: str,
    timeline_name: str,
    receipt_path: Path,
    subtitle_path: Path | None,
    include_subtitle_track: bool,
    expected_frames: int | None,
    launch_nogui: bool,
    launch_gui: bool,
    stop_resolve: bool,
    delete_project: bool,
    export_project_path: Path | None,
    source_clips_path: Path | None,
    render: bool,
    render_output_path: Path | None,
    render_format: str | None,
    render_codec: str | None,
    render_mode: str,
    render_subtitle_format: str | None,
    render_timeout: float | None,
) -> tuple[list[str], dict[str, str], Path]:
    script_path = resolve_bridge_script_path(settings)
    install_dir = detect_resolve_install(settings)
    python_exe, _ = resolve_python_path(settings, install_dir)
    script_api = resolve_script_api_path(settings)
    script_lib = resolve_script_lib_path(settings, install_dir)
    substitutions = {
        "script": str(script_path),
        "export": str(export_path),
        "format": fmt,
        "project": project_name,
        "timeline": timeline_name,
        "receipt": str(receipt_path),
        "subtitle": str(subtitle_path) if subtitle_path is not None else "",
        "expected_frames": str(expected_frames) if expected_frames is not None else "",
        "launch_nogui": "1" if launch_nogui else "0",
        "launch_gui": "1" if launch_gui else "0",
        "stop_resolve": "1" if stop_resolve else "0",
        "delete_project": "1" if delete_project else "0",
        "include_subtitle_track": "1" if include_subtitle_track else "0",
        "export_project": str(export_project_path) if export_project_path else "",
        "source_clips_path": str(source_clips_path) if source_clips_path else "",
        "render": "1" if render else "0",
        "render_output": str(render_output_path) if render_output_path else "",
        "render_format": render_format or "",
        "render_codec": render_codec or "",
        "render_mode": render_mode,
        "render_subtitle_format": render_subtitle_format or "",
        "render_timeout": (
            str(render_timeout) if render_timeout is not None else ""
        ),
        "install_dir": str(install_dir) if install_dir is not None else "",
        "python": python_exe,
    }
    command_raw = adapter_setting(settings, "TELA_RESOLVE_BRIDGE_CMD")
    if command_raw:
        tokens = _tokenize_command(command_raw)
        if not tokens:
            raise Error(
                "resolve_bridge_config_invalid",
                503,
                reason="TELA_RESOLVE_BRIDGE_CMD is empty or not an argv list",
            )
        argv = [_PLACEHOLDER.sub(lambda m: substitutions.get(m.group(1), m.group(0)), tok) for tok in tokens]
    else:
        argv = [
            python_exe,
            str(script_path),
            "--export",
            str(export_path),
            "--format",
            fmt,
            "--project",
            project_name,
            "--timeline",
            timeline_name,
            "--receipt",
            str(receipt_path),
            "--connect-timeout",
            str(int(adapter_float(settings, "TELA_RESOLVE_BRIDGE_TIMEOUT", 180.0, minimum=1.0, maximum=600.0))),
        ]
        if install_dir is not None:
            argv += ["--resolve-install-dir", str(install_dir)]
        if subtitle_path is not None:
            argv += ["--subtitle", str(subtitle_path)]
        if include_subtitle_track:
            argv.append("--include-subtitle-track")
        if expected_frames is not None:
            argv += ["--expected-frames", str(int(expected_frames))]
        if launch_nogui:
            argv.append("--launch-nogui")
        if launch_gui:
            argv.append("--launch-gui")
        if stop_resolve:
            argv.append("--stop-resolve")
        if delete_project:
            argv.append("--delete-project")
        if export_project_path is not None:
            argv += ["--export-project", str(export_project_path)]
        if source_clips_path is not None:
            argv += ["--source-clips-path", str(source_clips_path)]
        if render:
            argv.append("--render")
            if render_output_path is not None:
                argv += ["--render-output", str(render_output_path)]
            if render_format:
                argv += ["--render-format", render_format]
            if render_codec:
                argv += ["--render-codec", render_codec]
            if render_mode:
                argv += ["--render-mode", render_mode]
            if render_subtitle_format:
                argv += ["--render-subtitle-format", render_subtitle_format]
            effective_render_timeout = (
                float(render_timeout)
                if render_timeout is not None
                else adapter_float(
                    settings,
                    "TELA_RESOLVE_RENDER_TIMEOUT",
                    600.0,
                    minimum=1.0,
                    maximum=1800.0,
                )
            )
            argv += ["--render-timeout", str(effective_render_timeout)]
    env = build_env(settings.data_root)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if install_dir is not None:
        env["TELA_RESOLVE_INSTALL_DIR"] = str(install_dir)
    env["RESOLVE_SCRIPT_API"] = str(script_api)
    if script_lib is not None:
        env["RESOLVE_SCRIPT_LIB"] = str(script_lib)
    modules_dir = script_api / "Modules"
    existing_pythonpath = env.get("PYTHONPATH") or ""
    env["PYTHONPATH"] = (
        str(modules_dir) + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
    )
    workdir = Path(settings.data_root) / "temp" / "resolve-bridge"
    workdir.mkdir(parents=True, exist_ok=True)
    return argv, env, workdir


def _tail(text: str | None, limit: int = 2000) -> str:
    if not text:
        return ""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[-limit:]


def _parse_receipt_stdout(stdout: str) -> dict[str, Any] | None:
    for line in reversed((stdout or "").splitlines()):
        candidate = line.strip()
        if not candidate.startswith("{"):
            continue
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _read_receipt(receipt_path: Path) -> dict[str, Any] | None:
    if not receipt_path.is_file():
        return None
    try:
        parsed = json.loads(receipt_path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def execute_bridge(
    settings: Settings,
    *,
    export_path: Path,
    fmt: str,
    project_name: str,
    timeline_name: str,
    receipt_path: Path,
    subtitle_path: Path | None = None,
    include_subtitle_track: bool = False,
    expected_frames: int | None = None,
    launch_nogui: bool = False,
    launch_gui: bool = False,
    stop_resolve: bool = False,
    delete_project: bool = False,
    export_project_path: Path | None = None,
    source_clips_path: Path | None = None,
    render: bool = False,
    render_output_path: Path | None = None,
    render_format: str | None = None,
    render_codec: str | None = None,
    render_mode: str = "single",
    render_subtitle_format: str | None = None,
    render_timeout: float | None = None,
    runner=None,
) -> dict[str, Any]:
    """Invoke the Resolve bridge script and return its parsed receipt."""

    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        argv, env, workdir = _build_command_and_env(
            settings,
            export_path=export_path,
            fmt=fmt,
            project_name=project_name,
            timeline_name=timeline_name,
            receipt_path=receipt_path,
            subtitle_path=subtitle_path,
            include_subtitle_track=include_subtitle_track,
            expected_frames=expected_frames,
            launch_nogui=launch_nogui,
            launch_gui=launch_gui,
            stop_resolve=stop_resolve,
            delete_project=delete_project,
            export_project_path=export_project_path,
            source_clips_path=source_clips_path,
            render=render,
            render_output_path=render_output_path,
            render_format=render_format,
            render_codec=render_codec,
            render_mode=render_mode,
            render_subtitle_format=render_subtitle_format,
            render_timeout=render_timeout,
        )
    except Error as exc:
        return {
            "ok": False,
            "receipt": None,
            "error": {
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
            },
            "timed_out": False,
            "returncode": None,
            "duration_sec": 0.0,
            "stdout_tail": "",
            "stderr_tail": "",
            "argv": [],
            "receipt_path": str(receipt_path),
        }
    timeout = adapter_float(
        settings, "TELA_RESOLVE_BRIDGE_TIMEOUT", 180.0, minimum=1.0, maximum=600.0
    )
    if render:
        effective_render_timeout = float(
            render_timeout
            if render_timeout is not None
            else adapter_float(
                settings,
                "TELA_RESOLVE_RENDER_TIMEOUT",
                600.0,
                minimum=1.0,
                maximum=1800.0,
            )
        )
        timeout = min(3600.0, max(timeout, effective_render_timeout + 60.0))
    execute = runner or run_process
    try:
        result = execute(
            argv,
            base_env=env,
            inherit_env=False,
            cwd=workdir,
            timeout=timeout,
            max_output=200_000,
        )
    except Exception as exc:
        return {
            "ok": False,
            "receipt": None,
            "error": {
                "code": "resolve_bridge_spawn_failed",
                "message": f"{type(exc).__name__}: {exc}",
                "details": {},
            },
            "timed_out": False,
            "returncode": None,
            "duration_sec": 0.0,
            "stdout_tail": "",
            "stderr_tail": "",
            "argv": argv,
            "receipt_path": str(receipt_path),
        }
    if not isinstance(result, ProcessResult):
        # Allow lightweight fake runners in tests.
        result = ProcessResult(
            args=tuple(argv),
            returncode=getattr(result, "returncode", None),
            stdout=getattr(result, "stdout", ""),
            stderr=getattr(result, "stderr", ""),
            duration=getattr(result, "duration", 0.0),
            timed_out=getattr(result, "timed_out", False),
            cancelled=getattr(result, "cancelled", False),
            truncated=getattr(result, "truncated", False),
        )
    receipt = _read_receipt(receipt_path)
    if receipt is None:
        receipt = _parse_receipt_stdout(result.stdout)
    if receipt is None:
        code = "resolve_bridge_timeout" if result.timed_out else "resolve_bridge_no_receipt"
        message = (
            "Resolve bridge timed out before producing a receipt"
            if result.timed_out
            else "Resolve bridge exited without a readable JSON receipt"
        )
        receipt = {
            "schema": RECEIPT_SCHEMA,
            "ok": False,
            "status": "failed",
            "error": {
                "code": code,
                "message": message,
                "details": {
                    "returncode": result.returncode,
                    "stdout_tail": _tail(result.stdout, 500),
                    "stderr_tail": _tail(result.stderr, 500),
                },
            },
        }
    ok = bool(result.ok and receipt.get("ok"))
    error = receipt.get("error")
    if not ok and not isinstance(error, dict):
        error = {
            "code": "resolve_bridge_timeout" if result.timed_out else "resolve_bridge_failed",
            "message": (
                "Resolve bridge timed out"
                if result.timed_out
                else f"Resolve bridge exited with status {result.returncode}"
            ),
            "details": {"stderr_tail": _tail(result.stderr, 500)},
        }
    return {
        "ok": ok,
        "receipt": receipt,
        "error": None if ok else error,
        "timed_out": bool(result.timed_out),
        "returncode": result.returncode,
        "duration_sec": result.duration,
        "stdout_tail": _tail(result.stdout, 1200),
        "stderr_tail": _tail(result.stderr, 1200),
        "argv": argv,
        "receipt_path": str(receipt_path),
    }


_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"',;)\]]*")
_UNIX_PATH_RE = re.compile(r"(?<![\w:])/(?:[^\s\"',;)\]]+/?)+")


def sanitize_text(value: Any) -> str:
    """Redact host absolute paths from user-visible error/warning text."""

    text = str(value)
    text = _WIN_PATH_RE.sub("<path>", text)
    text = _UNIX_PATH_RE.sub("<path>", text)
    return text


def public_receipt(receipt: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a receipt copy without host absolute paths for API responses."""

    if not isinstance(receipt, dict):
        return None
    resolve_info = receipt.get("resolve") if isinstance(receipt.get("resolve"), dict) else {}
    export_info = receipt.get("export") if isinstance(receipt.get("export"), dict) else {}
    project = receipt.get("project") if isinstance(receipt.get("project"), dict) else {}
    subtitles = (
        receipt.get("subtitles") if isinstance(receipt.get("subtitles"), dict) else {}
    )
    render_info = (
        receipt.get("render") if isinstance(receipt.get("render"), dict) else {}
    )

    def _public_render() -> dict[str, Any]:
        if not render_info.get("requested"):
            return {"requested": False}
        error = render_info.get("error")
        files = []
        for entry in render_info.get("files") or []:
            if not isinstance(entry, dict):
                continue
            files.append(
                {
                    "name": entry.get("name"),
                    "size": entry.get("size"),
                    "sha256": entry.get("sha256"),
                }
            )
        return {
            "requested": True,
            "ok": bool(render_info.get("ok")),
            "status": render_info.get("status"),
            "job_id": render_info.get("job_id"),
            "job_status": render_info.get("job_status"),
            "completion_percentage": render_info.get("completion_percentage"),
            "format": render_info.get("format"),
            "format_extension": render_info.get("format_extension"),
            "codec": render_info.get("codec"),
            "render_mode": render_info.get("render_mode"),
            "subtitle_format": render_info.get("subtitle_format"),
            "custom_name": render_info.get("custom_name"),
            "output_filename": render_info.get("output_filename"),
            "output_size_bytes": render_info.get("output_size_bytes"),
            "output_sha256": render_info.get("output_sha256"),
            "file_count": len(files),
            "files": files,
            "duration_sec": render_info.get("duration_sec"),
            "error": (
                {
                    "code": error.get("code"),
                    "message": sanitize_text(error.get("message")),
                }
                if isinstance(error, dict)
                else None
            ),
        }

    return {
        "schema": receipt.get("schema"),
        "ok": bool(receipt.get("ok")),
        "verified": bool(receipt.get("verified")),
        "subtitles_imported": bool(receipt.get("subtitles_imported")),
        "status": receipt.get("status"),
        "generated_at": receipt.get("generated_at"),
        "duration_sec": receipt.get("duration_sec"),
        "resolve": {
            key: resolve_info.get(key)
            for key in (
                "version",
                "launch_nogui",
                "launch_gui",
                "connection_mode",
                "connect_wait_sec",
                "project_manager",
                "current_project",
            )
            if key in resolve_info
        },
        "export": {
            key: export_info.get(key)
            for key in ("format", "sha256", "size_bytes")
            if key in export_info
        },
        "project": {
            key: project.get(key)
            for key in (
                "name",
                "created",
                "saved",
                "exported",
                "deleted",
                "delete_verification",
                "delete_skipped_reason",
            )
            if key in project
        },
        "timeline": receipt.get("timeline"),
        "subtitles": {
            **{
                key: subtitles.get(key)
                for key in (
                    "requested",
                    "srt_imported",
                    "track_added",
                    "method",
                    "track_count_before",
                    "track_count_after",
                    "timeline_extended",
                    "rolled_back",
                    "timeline_end_before",
                    "timeline_end_after_rollback",
                    "timeline_end_restored",
                    "timeline_end_after",
                    "timeline_end_after_append",
                    "timeline_start_frame",
                    "moved",
                    "cue_count",
                    "cue_count_expected",
                    "cues_match",
                )
                if key in subtitles
            },
            **(
                {"note": sanitize_text(subtitles.get("note"))}
                if subtitles.get("note") is not None
                else {}
            ),
            **(
                {"reported_cues": subtitles.get("reported_cues")}
                if isinstance(subtitles.get("reported_cues"), list)
                else {}
            ),
        },
        "render": _public_render(),
        "verification": receipt.get("verification"),
        "warnings": [sanitize_text(item) for item in (receipt.get("warnings") or [])],
        "error": (
            {
                "code": (receipt.get("error") or {}).get("code"),
                "message": sanitize_text((receipt.get("error") or {}).get("message")),
            }
            if isinstance(receipt.get("error"), dict)
            else None
        ),
    }


def bridge_failure_error(outcome: dict[str, Any]) -> Error:
    """Map a failed bridge outcome to a clear, path-redacted API error."""

    error = outcome.get("error") or {}
    code = str(error.get("code") or "resolve_bridge_failed")
    message = sanitize_text(error.get("message") or "Resolve bridge failed")
    raw_details = error.get("details") if isinstance(error.get("details"), dict) else {}
    safe_details = {
        key: raw_details[key]
        for key in ("hint", "waited_sec", "allowed", "external_scripting")
        if key in raw_details
    }
    details = {
        "bridge_error": code,
        "message": message,
        "hint": safe_details.get("hint")
        or (
            f"Set {EXTERNAL_SCRIPTING_PREFERENCE} to 'Local' (Resolve Studio) for "
            "GUI / existing-instance scripting, or use launch_nogui."
            if code in _UNAVAILABLE_CODES or code.startswith("resolve_")
            else None
        ),
        "returncode": outcome.get("returncode"),
        "timed_out": bool(outcome.get("timed_out")),
    }
    if "waited_sec" in safe_details:
        details["waited_sec"] = safe_details["waited_sec"]
    if "external_scripting" in safe_details:
        details["external_scripting"] = safe_details["external_scripting"]
    if outcome.get("timed_out") or code in {"resolve_bridge_timeout", "resolve_timeout"}:
        return Error("resolve_bridge_timeout", 504, **details)
    if code in _UNAVAILABLE_CODES or code.startswith("resolve_"):
        return Error("resolve_bridge_unavailable", 503, **details)
    return Error("resolve_bridge_failed", 502, **details)


__all__ = [
    "BRIDGE_STATUS_AVAILABLE",
    "BRIDGE_STATUS_NEEDS_RESOLVE",
    "BRIDGE_STATUS_UNAVAILABLE",
    "RECEIPT_ARTIFACT_KIND",
    "BridgeLockHandle",
    "bridge_failure_error",
    "bridge_lock_for",
    "default_project_name",
    "detect_resolve_install",
    "execute_bridge",
    "latest_bridge_receipt",
    "public_receipt",
    "resolve_bridge_block",
    "resolve_bridge_script_path",
    "resolve_bridge_status",
    "resolve_python_path",
    "resolve_script_api_path",
    "resolve_script_lib_path",
    "sanitize_text",
    "try_acquire_bridge_lock",
]
