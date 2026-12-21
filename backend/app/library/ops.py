"""Read-only Operations endpoints (disk, C: scan baseline, backups, GPU leases).

Nothing in this module executes a scan, deletes files, calls external
processes or exposes secret material (lease tokens are reported only as a
presence flag).
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..core.errors import Error
from . import paths, repository
from .models import (
    DEFAULT_DISK_MIN_FREE_BYTES,
    DISK_MIN_FREE_ENV,
    json_size,
    load_json,
    now_iso,
    scrub,
)

BASELINE_CANDIDATES = (
    "config/zero-c-scan-baseline.json",
    "logs/zero-c-scan-baseline.json",
    "logs/m0-final/zero-c-scan-baseline.json",
    "logs/zero-c-scan.json",
)
MAX_BASELINE_BYTES = 512 * 1024
MAX_INLINE_BASELINE_BYTES = 16 * 1024
MAX_BACKUP_BYTES = 256 * 1024
MAX_INLINE_BACKUP_BYTES = 8 * 1024
MAX_SUMMARY_FILES = 50
ALLOWLIST_KEYS = (
    "allowlist",
    "allowed_paths",
    "allowed",
    "allow",
    "excluded_paths",
    "exclusions",
)
LATEST_TIME_KEYS = ("scanned_at", "created_at", "timestamp", "generated_at", "updated_at")

GPU_QUERY_FIELDS = (
    "index",
    "name",
    "utilization.gpu",
    "memory.used",
    "memory.total",
    "temperature.gpu",
)
GPU_CSV_FORMAT = "csv,noheader,nounits"
DEFAULT_GPU_METRICS_TIMEOUT = 5.0
MIN_GPU_METRICS_TIMEOUT = 0.5
MAX_GPU_METRICS_TIMEOUT = 30.0
DEFAULT_GPU_METRICS_TTL = 1.5
MAX_GPU_METRICS_TTL = 60.0
MAX_GPU_DETAIL_CHARS = 240
NVIDIA_SMI_ENV = "TELA_NVIDIA_SMI"
GPU_METRICS_TIMEOUT_ENV = "TELA_GPU_METRICS_TIMEOUT"
GPU_METRICS_ENABLED_ENV = "TELA_GPU_METRICS"
GPU_METRICS_TTL_ENV = "TELA_GPU_METRICS_TTL"

_GPU_CACHE: dict[str, Any] = {}
_GPU_CACHE_LOCK = threading.Lock()


def _iso_from_epoch(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat(timespec="seconds")


def _min_free_bytes(state=None) -> int:
    override = getattr(state, "disk_min_free_bytes", None)
    if override is not None:
        return int(override)
    raw = os.getenv(DISK_MIN_FREE_ENV)
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return DEFAULT_DISK_MIN_FREE_BYTES


def disk_usage(data_root: Path | str, *, state=None) -> dict[str, Any]:
    root = Path(data_root).resolve()
    probe = root
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError as exc:
        raise Error("disk_usage_unavailable", 503, detail=str(exc)) from exc
    drive = (os.path.splitdrive(str(root))[0] or root.anchor or "/") if os.name == "nt" else (root.anchor or "/")
    total = int(usage.total)
    free = int(usage.free)
    used = int(usage.used)
    minimum = _min_free_bytes(state)
    return {
        "path": str(root),
        "drive": drive,
        "total_bytes": total,
        "used_bytes": used,
        "free_bytes": free,
        "percent_used": round((used / total) * 100, 2) if total else 0.0,
        "min_free_bytes": minimum,
        "low_space": free < minimum,
        "read_only": True,
        "checked_at": now_iso(),
    }


def _extract_allowlist(doc: Any) -> list[Any]:
    if isinstance(doc, list):
        return doc[:500]
    if not isinstance(doc, dict):
        return []
    for key in ALLOWLIST_KEYS:
        if key not in doc:
            continue
        value = doc[key]
        if isinstance(value, list):
            return value[:500]
        if isinstance(value, dict):
            nested = value.get("paths")
            if isinstance(nested, list):
                return nested[:500]
            return list(value.keys())[:500]
        break
    return []


def _extract_latest(doc: Any) -> dict[str, Any] | None:
    if not isinstance(doc, dict):
        return None
    latest: dict[str, Any] = {}
    for key in LATEST_TIME_KEYS:
        value = doc.get(key)
        if isinstance(value, (str, int, float)):
            latest["scanned_at"] = value
            break
    status = doc.get("status")
    if isinstance(status, str):
        latest["status"] = status
    for key in ("findings", "files", "recent_files"):
        value = doc.get(key)
        if isinstance(value, list):
            latest["findings_count"] = len(value)
            break
    if "findings_count" not in latest and isinstance(doc.get("findings_count"), int):
        latest["findings_count"] = doc["findings_count"]
    return latest or None


def _m0_final_summary(data_root: Path) -> dict[str, Any]:
    root = Path(data_root).resolve()
    try:
        relative, directory = paths.resolve_inside(
            root, "logs/m0-final", field="logs/m0-final", allow_root=False
        )
    except Error:
        return {"present": False, "path": "logs/m0-final", "count": 0, "files": []}
    if not directory.is_dir():
        return {"present": False, "path": relative, "count": 0, "files": []}
    files: list[dict[str, Any]] = []
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name)
    except OSError:
        entries = []
    for entry in entries:
        if len(files) >= MAX_SUMMARY_FILES:
            break
        try:
            rel, resolved = paths.resolve_inside(
                root, f"{relative}/{entry.name}", field="logs/m0-final"
            )
        except Error:
            continue
        if not resolved.is_file():
            continue
        try:
            stat = resolved.stat()
        except OSError:
            continue
        files.append(
            {
                "name": entry.name,
                "path": rel,
                "size_bytes": stat.st_size,
                "modified_at": _iso_from_epoch(stat.st_mtime),
            }
        )
    return {"present": True, "path": relative, "count": len(files), "files": files}


def c_scan_status(data_root: Path | str) -> dict[str, Any]:
    root = Path(data_root).resolve()
    source: str | None = None
    baseline: Any = None
    allowlist: list[Any] = []
    latest: dict[str, Any] | None = None
    status = "unknown"
    error: str | None = None

    selected: tuple[str, Path] | None = None
    for candidate in BASELINE_CANDIDATES:
        try:
            relative, resolved = paths.resolve_inside(root, candidate, field="baseline")
        except Error:
            continue
        if resolved.is_file():
            selected = (relative, resolved)
            break

    if selected is not None:
        source, resolved = selected
        doc: Any = None
        size = 0
        try:
            size = resolved.stat().st_size
            if size > MAX_BASELINE_BYTES:
                status, error = "invalid", "baseline_too_large"
            else:
                raw = resolved.read_text(encoding="utf8")
                doc = json.loads(raw)
        except (OSError, UnicodeDecodeError):
            status, error = "invalid", "baseline_unreadable"
        except ValueError:
            status, error = "invalid", "invalid_json"
        if status != "invalid" and doc is not None:
            if isinstance(doc, (dict, list)):
                status = "available"
                allowlist = _extract_allowlist(doc)
                latest = _extract_latest(doc)
                if json_size(doc) <= MAX_INLINE_BASELINE_BYTES:
                    baseline = scrub(doc)
                else:
                    baseline = {
                        "summary_only": True,
                        "size_bytes": size,
                        "keys": sorted(doc.keys())[:50] if isinstance(doc, dict) else None,
                    }
            else:
                status, error = "invalid", "unsupported_json"

    result: dict[str, Any] = {
        "status": status,
        "source": source,
        "allowlist": allowlist,
        "latest": latest,
        "baseline": baseline,
        "m0_final": _m0_final_summary(root),
        "scan_executed": False,
        "checked_at": now_iso(),
    }
    if error is not None:
        result["error"] = error
    return result


def backups_status(data_root: Path | str) -> dict[str, Any]:
    root = Path(data_root).resolve()
    empty = {
        "status": "none",
        "backups": [],
        "count": 0,
        "checked_at": now_iso(),
    }
    try:
        _, logs_dir = paths.resolve_inside(root, "logs", field="logs")
    except Error:
        return empty
    if not logs_dir.is_dir():
        return empty

    candidates: list[tuple[float, str, Path, str]] = []
    for folder, dirs, files in os.walk(logs_dir, followlinks=False):
        folder_path = Path(folder)
        try:
            rel_depth = len(folder_path.resolve().relative_to(logs_dir.resolve()).parts)
        except (OSError, ValueError):
            dirs[:] = []
            continue
        if rel_depth >= 2:
            dirs[:] = []
        # Keep deterministic order and skip directories that escape the root.
        dirs.sort()
        for name in sorted(files):
            if not name.lower().endswith(".json"):
                continue
            try:
                relative, resolved = paths.resolve_inside(
                    root, str(folder_path / name), field="backup"
                )
            except Error:
                continue
            lowered = relative.lower()
            if "backup" not in lowered:
                continue
            if not resolved.is_file():
                continue
            try:
                stat = resolved.stat()
            except OSError:
                continue
            candidates.append((stat.st_mtime, name, resolved, relative))
    candidates.sort(key=lambda item: (-item[0], item[3]))

    backups: list[dict[str, Any]] = []
    for mtime, name, resolved, relative in candidates[:MAX_SUMMARY_FILES]:
        try:
            size = resolved.stat().st_size
        except OSError:
            continue
        manifest: Any = None
        if size <= MAX_BACKUP_BYTES:
            try:
                doc = load_json(resolved.read_text(encoding="utf8"), None)
            except (OSError, UnicodeDecodeError):
                doc = None
            if isinstance(doc, dict):
                if json_size(doc) <= MAX_INLINE_BACKUP_BYTES:
                    manifest = scrub(doc)
                else:
                    manifest = {
                        "summary_only": True,
                        "size_bytes": size,
                        "keys": sorted(doc.keys())[:50],
                    }
        backups.append(
            {
                "name": name,
                "path": relative,
                "size_bytes": size,
                "modified_at": _iso_from_epoch(mtime),
                "manifest": manifest,
            }
        )
    return {
        "status": "available" if backups else "none",
        "backups": backups,
        "count": len(backups),
        "checked_at": now_iso(),
    }


def gpu_leases(
    db,
    *,
    state: str | None = None,
    job_type: str | None = None,
    active: bool | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    now = time.time()
    if not repository.table_exists(db, "gpu_lease"):
        return {
            "leases": [],
            "count": 0,
            "total": 0,
            "counts": {"active": 0, "expired": 0, "released": 0, "other": 0},
            "active_count": 0,
            "checked_at": now_iso(),
        }
    rows = db.execute(
        "SELECT * FROM gpu_lease ORDER BY created_at DESC, id DESC"
    ).fetchall()
    counts = {"active": 0, "expired": 0, "released": 0, "other": 0}
    entries: list[dict[str, Any]] = []
    for row in rows:
        data = dict(row)
        row_state = str(data.get("state") or "").strip().lower()
        expires = data.get("lease_expires_at")
        try:
            expired = row_state == "active" and expires is not None and float(expires) <= now
        except (TypeError, ValueError):
            expired = False
        if row_state == "active" and not expired:
            counts["active"] += 1
        elif expired:
            counts["expired"] += 1
        elif row_state == "released":
            counts["released"] += 1
        else:
            counts["other"] += 1
        entries.append(
            {
                "id": data.get("id"),
                "job_type": data.get("job_type"),
                "target": data.get("target"),
                "vram_mb": data.get("vram_mb"),
                "mode": data.get("mode"),
                "preemptible": bool(data.get("preemptible")),
                "state": row_state or None,
                "expired": expired,
                "lease_expires_at": expires,
                "heartbeat_at": data.get("heartbeat_at"),
                "created_at": data.get("created_at"),
                "lease_token_present": bool(data.get("lease_token")),
            }
        )
    filtered = entries
    if state is not None:
        wanted = state.strip().lower()
        filtered = [item for item in filtered if item["state"] == wanted]
    if job_type is not None:
        filtered = [item for item in filtered if item["job_type"] == job_type]
    if active is not None:
        filtered = [
            item
            for item in filtered
            if (item["state"] == "active" and not item["expired"]) is bool(active)
        ]
    page = filtered[:limit]
    return {
        "leases": page,
        "count": len(page),
        "total": len(entries),
        "counts": counts,
        "active_count": counts["active"],
        "checked_at": now_iso(),
    }


def _gpu_metrics_enabled() -> bool:
    raw = os.getenv(GPU_METRICS_ENABLED_ENV)
    if raw is None:
        return True
    return raw.strip().lower() not in ("0", "false", "no", "off", "disabled")


def _gpu_metrics_timeout(state=None) -> float:
    override = getattr(state, "gpu_metrics_timeout", None)
    if override is not None:
        try:
            value = float(override)
        except (TypeError, ValueError):
            value = None
        if value is not None and value == value:
            return min(MAX_GPU_METRICS_TIMEOUT, max(MIN_GPU_METRICS_TIMEOUT, value))
    raw = os.getenv(GPU_METRICS_TIMEOUT_ENV)
    if raw:
        try:
            value = float(raw.strip())
        except ValueError:
            value = None
        if value is not None and value == value and value not in (float("inf"), float("-inf")):
            return min(MAX_GPU_METRICS_TIMEOUT, max(MIN_GPU_METRICS_TIMEOUT, value))
    return DEFAULT_GPU_METRICS_TIMEOUT


def _find_nvidia_smi() -> str | None:
    override = (os.getenv(NVIDIA_SMI_ENV) or "").strip()
    if override:
        return override
    found = shutil.which("nvidia-smi")
    if found:
        return found
    if os.name == "nt":
        system_root = os.getenv("SystemRoot") or r"C:\Windows"
        candidate = Path(system_root) / "System32" / "nvidia-smi.exe"
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            return None
    return None


def clear_gpu_metrics_cache() -> None:
    with _GPU_CACHE_LOCK:
        _GPU_CACHE.clear()


def _gpu_metrics_ttl() -> float:
    raw = os.getenv(GPU_METRICS_TTL_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_GPU_METRICS_TTL
    try:
        value = float(raw.strip())
    except ValueError:
        return DEFAULT_GPU_METRICS_TTL
    if value != value or value in (float("inf"), float("-inf")):
        return DEFAULT_GPU_METRICS_TTL
    return min(MAX_GPU_METRICS_TTL, max(0.0, value))


def _parse_optional_number(raw: str) -> float | None:
    text = raw.strip()
    if not text or text.upper() in {"N/A", "[N/A]", "NA", "[NA]", "UNKNOWN", "[UNKNOWN]", "NOT SUPPORTED", "[NOT SUPPORTED]"}:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


def _first_line(text: str, limit: int = MAX_GPU_DETAIL_CHARS) -> str | None:
    for line in text.splitlines():
        cleaned = line.strip()
        if cleaned:
            return cleaned[:limit]
    return None


def parse_gpu_csv(stdout: str) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Parse ``nvidia-smi --format=csv,noheader,nounits`` output.

    Returns ``(gpus, error)``. Any malformed line fails the whole parse so we
    never report partially fabricated GPU readings.
    """

    gpus: list[dict[str, Any]] = []
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    for line in lines:
        parts = [part.strip() for part in line.split(",")]
        if len(parts) != len(GPU_QUERY_FIELDS):
            return None, f"expected {len(GPU_QUERY_FIELDS)} columns, got {len(parts)}"
        try:
            index = int(parts[0])
        except ValueError:
            return None, "invalid index"
        name = parts[1]
        if not name:
            return None, "missing gpu name"
        utilization = _parse_optional_number(parts[2])
        memory_used = _parse_optional_number(parts[3])
        memory_total = _parse_optional_number(parts[4])
        temperature = _parse_optional_number(parts[5])
        memory_percent: float | None = None
        if memory_used is not None and memory_total is not None and memory_total > 0:
            memory_percent = round((memory_used / memory_total) * 100, 2)
        gpus.append(
            {
                "index": index,
                "name": name,
                "utilization_percent": utilization,
                "memory_used_mb": memory_used,
                "memory_total_mb": memory_total,
                "memory_used_percent": memory_percent,
                "temperature_c": temperature,
            }
        )
    if not gpus:
        return None, "no output"
    return gpus, None


def _run_gpu_probe(executable: str, timeout: float) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": "unknown",
        "source": "nvidia-smi",
        "read_only": True,
        "gpus": [],
        "count": 0,
        "reason": None,
        "detail": None,
        "checked_at": now_iso(),
    }
    argv = [
        executable,
        "--query-gpu=" + ",".join(GPU_QUERY_FIELDS),
        "--format=" + GPU_CSV_FORMAT,
    ]
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "check": False,
        "shell": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(argv, **kwargs)
    except subprocess.TimeoutExpired:
        result["reason"] = "nvidia_smi_timeout"
        result["detail"] = f"timed out after {timeout:g}s"
        return result
    except FileNotFoundError:
        result["reason"] = "nvidia_smi_not_found"
        return result
    except (PermissionError, OSError) as exc:
        result["reason"] = "nvidia_smi_unavailable"
        result["detail"] = f"{type(exc).__name__}: {exc}"[:MAX_GPU_DETAIL_CHARS]
        return result
    returncode = getattr(proc, "returncode", None)
    stdout = getattr(proc, "stdout", "") or ""
    stderr = getattr(proc, "stderr", "") or ""
    if returncode != 0:
        result["reason"] = "nvidia_smi_failed"
        result["returncode"] = returncode
        detail = _first_line(stderr) or _first_line(stdout)
        if detail is None and returncode is not None:
            detail = f"exit code {returncode}"
        result["detail"] = detail
        return result
    if not stdout.strip():
        if stderr.strip():
            result["reason"] = "nvidia_smi_failed"
            result["detail"] = _first_line(stderr)
        else:
            result["reason"] = "no_gpus"
        return result
    gpus, error = parse_gpu_csv(stdout)
    if gpus is None:
        result["reason"] = "invalid_output"
        result["detail"] = error
        return result
    result["status"] = "available"
    result["gpus"] = gpus
    result["count"] = len(gpus)
    return result


def gpu_metrics(state=None) -> dict[str, Any]:
    """Read-only live GPU utilization/memory via ``nvidia-smi``.

    Never fabricates readings: missing binary, unsupported platform, timeout,
    non-zero exit, empty output or unparseable output all return
    ``status="unknown"`` with a reason and an empty ``gpus`` list.

    Successful/unavailable probes are cached for ``TELA_GPU_METRICS_TTL``
    seconds (default 1.5s, ``0`` disables) and serialized with a lock so
    concurrent pollers share one ``nvidia-smi`` subprocess (singleflight).
    """

    if not _gpu_metrics_enabled():
        result: dict[str, Any] = {
            "status": "unknown",
            "source": "nvidia-smi",
            "read_only": True,
            "gpus": [],
            "count": 0,
            "reason": "disabled",
            "detail": None,
            "checked_at": now_iso(),
        }
        return result
    executable = _find_nvidia_smi()
    if executable is None:
        return {
            "status": "unknown",
            "source": "nvidia-smi",
            "read_only": True,
            "gpus": [],
            "count": 0,
            "reason": (
                "unsupported_platform" if sys.platform == "darwin" else "nvidia_smi_not_found"
            ),
            "detail": None,
            "checked_at": now_iso(),
        }
    timeout = _gpu_metrics_timeout(state)
    ttl = _gpu_metrics_ttl()
    key = (executable, timeout)
    with _GPU_CACHE_LOCK:
        now = time.monotonic()
        if ttl > 0:
            cached = _GPU_CACHE.get("entry")
            if (
                isinstance(cached, dict)
                and cached.get("key") == key
                and float(cached.get("expires_at", 0.0)) > now
            ):
                return copy.deepcopy(cached["result"])
        result = _run_gpu_probe(executable, timeout)
        if ttl > 0:
            _GPU_CACHE["entry"] = {
                "key": key,
                "expires_at": now + ttl,
                "result": copy.deepcopy(result),
            }
        return result
