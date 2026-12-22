"""Operations endpoints (disk, C: scan baseline/history, backups, GPU leases/metrics).

The read-only GET endpoints never delete files, never execute arbitrary
commands and never expose secret material (lease tokens are reported only as a
presence flag).  Two bounded, opt-in side channels write JSONL history files
under ``<data_root>/logs/``: successful ``nvidia-smi`` GPU probe samples
(``gpu-metrics-history.jsonl``) and completed C: scan runs
(``c-scan-history.jsonl``).  Admin-triggered ops runs execute the fixed
PowerShell scripts under ``scripts/windows`` (see the bottom half of this
module).
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..core import events as core_events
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

logger = logging.getLogger(__name__)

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
GPU_PROCESS_QUERY_FIELDS = ("pid", "process_name", "used_memory")
MAX_GPU_PROCESSES = 128
GPU_HISTORY_FILE = "logs/gpu-metrics-history.jsonl"
GPU_HISTORY_RETENTION_ENV = "TELA_GPU_HISTORY_RETENTION_HOURS"
GPU_HISTORY_MAX_SAMPLES_ENV = "TELA_GPU_HISTORY_MAX_SAMPLES"
GPU_HISTORY_MIN_INTERVAL_ENV = "TELA_GPU_HISTORY_MIN_INTERVAL_SEC"
DEFAULT_GPU_HISTORY_RETENTION_HOURS = 24.0
MIN_GPU_HISTORY_RETENTION_HOURS = 0.05
MAX_GPU_HISTORY_RETENTION_HOURS = 720.0
DEFAULT_GPU_HISTORY_MAX_SAMPLES = 5000
MAX_GPU_HISTORY_MAX_SAMPLES = 50000
MAX_GPU_HISTORY_LIMIT = 5000
MAX_GPU_HISTORY_BYTES = 2 * 1024 * 1024
GPU_HISTORY_COMPACT_RATIO = 0.75
DEFAULT_GPU_HISTORY_MIN_INTERVAL_SEC = 10.0
MAX_GPU_HISTORY_MIN_INTERVAL_SEC = 3600.0
MAX_GPU_HISTORY_PROCESSES = 64
CSCAN_HISTORY_FILE = "logs/c-scan-history.jsonl"
MAX_CSCAN_HISTORY_ENTRIES = 200
MAX_CSCAN_HISTORY_FINDINGS = 200
MAX_CSCAN_HISTORY_BYTES = 2 * 1024 * 1024
MAX_CSCAN_VERDICT_CHARS = 300
CSCAN_ALERT_THRESHOLD_ENV = "TELA_CSCAN_ALERT_THRESHOLD"
CSCAN_ALERT_NEW_FINDINGS_ENV = "TELA_CSCAN_ALERT_ON_NEW_FINDINGS"
DEFAULT_CSCAN_ALERT_THRESHOLD = 0
MAX_CSCAN_ALERT_THRESHOLD = 1000000
OPENAPI_METHODS = ("get", "post", "put", "patch", "delete", "options", "head", "trace")
RUN_ID_RE_GPU = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$"
GPU_LEASE_ID_RE = re.compile(RUN_ID_RE_GPU)
DEFAULT_GPU_LEASE_TTL = 60
MIN_GPU_LEASE_TTL = 1
MAX_GPU_LEASE_TTL = 3600

_GPU_CACHE: dict[str, Any] = {}
_GPU_CACHE_LOCK = threading.Lock()
_GPU_HISTORY_LOCK = threading.Lock()
_GPU_HISTORY_LAST: dict[str, float] = {}
_CSCAN_HISTORY_LOCK = threading.Lock()


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "disabled", "")


def _env_float_clamped(
    name: str, default: float, minimum: float, maximum: float
) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value != value or value in (float("inf"), float("-inf")):
        return default
    return min(maximum, max(minimum, value))


def _env_int_clamped(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return min(maximum, max(minimum, value))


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
            relative_parts = folder_path.resolve().relative_to(logs_dir.resolve()).parts
        except (OSError, ValueError):
            dirs[:] = []
            continue
        if relative_parts and relative_parts[0] == OPS_RUNS_DIR.split("/")[-1]:
            # Admin ops execution receipts live in logs/ops-runs and are served
            # by GET /system/ops/runs; they are not backup manifests.
            dirs[:] = []
            continue
        rel_depth = len(relative_parts)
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


def openapi_summary(schema: dict[str, Any]) -> dict[str, Any]:
    """Summarize an OpenAPI document: counts, groups, tags and a stable digest.

    Pure function over ``app.openapi()`` output so tests can call it with a
    synthetic schema; it never exposes server paths or secrets.
    """

    paths = schema.get("paths") if isinstance(schema, dict) else None
    paths = paths if isinstance(paths, dict) else {}
    groups: dict[str, dict[str, Any]] = {}
    tags: dict[str, int] = {}
    operation_count = 0
    deprecated = 0
    for path, item in paths.items():
        if not isinstance(item, dict):
            continue
        operations = [
            (str(method).lower(), operation)
            for method, operation in item.items()
            if str(method).lower() in OPENAPI_METHODS and isinstance(operation, dict)
        ]
        relative = path[len("/api/v1/") :] if path.startswith("/api/v1/") else path.lstrip("/")
        group_name = relative.split("/", 1)[0] if relative else "(root)"
        group = groups.setdefault(
            group_name,
            {"group": group_name, "paths": 0, "operations": 0, "methods": {}},
        )
        group["paths"] += 1
        for method, operation in operations:
            operation_count += 1
            group["operations"] += 1
            upper = method.upper()
            group["methods"][upper] = group["methods"].get(upper, 0) + 1
            if operation.get("deprecated"):
                deprecated += 1
            for tag in operation.get("tags") or []:
                if isinstance(tag, str):
                    tags[tag] = tags.get(tag, 0) + 1
    components = schema.get("components") if isinstance(schema, dict) else None
    components = components if isinstance(components, dict) else {}
    schemas = components.get("schemas")
    security_schemes = components.get("securitySchemes")
    try:
        canonical = json.dumps(schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.sha256(canonical.encode("utf8")).hexdigest()
    except (TypeError, ValueError):  # pragma: no cover - defensive
        digest = None
    info = schema.get("info") if isinstance(schema, dict) else None
    info = info if isinstance(info, dict) else {}
    return {
        "title": info.get("title"),
        "version": info.get("version"),
        "openapi": schema.get("openapi") if isinstance(schema, dict) else None,
        "path_count": len(paths),
        "operation_count": operation_count,
        "method_path_count": operation_count,
        "deprecated_operations": deprecated,
        "groups": sorted(
            groups.values(), key=lambda item: (-item["operations"], item["group"])
        ),
        "tags": [
            {"tag": name, "operations": count}
            for name, count in sorted(tags.items(), key=lambda pair: (-pair[1], pair[0]))
        ],
        "schema_count": len(schemas) if isinstance(schemas, dict) else 0,
        "security_schemes": sorted(security_schemes.keys())
        if isinstance(security_schemes, dict)
        else [],
        "schema_sha256": digest,
        "generated_at": now_iso(),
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
        entry = _gpu_lease_entry(row, now)
        if entry["state"] == "active" and not entry["expired"]:
            counts["active"] += 1
        elif entry["expired"]:
            counts["expired"] += 1
        elif entry["state"] == "released":
            counts["released"] += 1
        else:
            counts["other"] += 1
        entries.append(entry)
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


def _gpu_lease_entry(row, now: float | None = None) -> dict[str, Any]:
    data = dict(row)
    now = time.time() if now is None else now
    row_state = str(data.get("state") or "").strip().lower()
    expires = data.get("lease_expires_at")
    try:
        expired = row_state == "active" and expires is not None and float(expires) <= now
    except (TypeError, ValueError):
        expired = False
    row_id = data.get("id")
    token = data.get("lease_token")
    # Legacy rows written by the old generation bridge used the secret
    # lease_token as ``id``.  Never echo that token back: derive a stable
    # public handle for serialization instead.
    if token and row_id == token:
        public_id = "gl_" + hashlib.sha256(str(token).encode()).hexdigest()[:16]
    else:
        public_id = row_id
    origin = data.get("origin")
    if not origin:
        origin = "legacy" if (token and row_id == token) else "internal"
    return {
        "id": public_id,
        "job_type": data.get("job_type"),
        "target": data.get("target"),
        "vram_mb": data.get("vram_mb"),
        "mode": data.get("mode"),
        "preemptible": bool(data.get("preemptible")),
        "gpu_index": data.get("gpu_index"),
        "origin": origin,
        "owner": data.get("owner"),
        "state": row_state or None,
        "expired": expired,
        "lease_expires_at": expires,
        "heartbeat_at": data.get("heartbeat_at"),
        "created_at": data.get("created_at"),
        "lease_token_present": bool(data.get("lease_token")),
    }


def _gpu_lease_manager(state):
    generation = getattr(state, "generation", None) if state is not None else None
    manager = getattr(generation, "gpu_manager", None)
    if manager is None:
        raise Error(
            "gpu_lease_unavailable",
            503,
            reason="generation GPU lease manager is not available",
        )
    return manager


def _append_gpu_lease_event(
    db,
    kind: str,
    lease_id: str,
    payload: dict[str, Any],
) -> None:
    try:
        core_events.append(db, kind, lease_id, payload, None)
    except Exception as exc:  # pragma: no cover - defensive logging only
        logger.warning("failed to append %s event: %s", kind, exc)


def acquire_gpu_lease(
    state,
    db,
    *,
    job_type: str,
    target: str,
    vram_mb: int,
    mode: str = "shared",
    preemptible: bool = False,
    ttl_sec: int = DEFAULT_GPU_LEASE_TTL,
    gpu_index: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Acquire an HTTP-requested GPU lease on the shared core manager.

    The public lease ``id`` is a generated handle; the underlying
    ``lease_token`` is stored in ``gpu_lease`` but never returned by the API.
    """

    from ..core.models import GpuLeaseRequest

    manager = _gpu_lease_manager(state)
    ttl = min(MAX_GPU_LEASE_TTL, max(MIN_GPU_LEASE_TTL, int(ttl_sec)))
    request = GpuLeaseRequest(
        job_type=job_type,
        target=target,
        vram_mb=int(vram_mb),
        mode=mode,
        preemptible=bool(preemptible),
        gpu_index=gpu_index,
    )
    try:
        grant = manager.acquire(request, ttl=ttl)
    except Error as exc:
        raise Error(
            exc.code or "gpu_busy",
            getattr(exc, "status", 409) or 409,
            **dict(exc.details or {}),
        ) from None
    lease_id = "gl_" + uuid4().hex[:16]
    now = time.time()
    stamp = now_iso()
    try:
        if repository.table_exists(db, "gpu_lease"):
            columns = repository.table_columns(db, "gpu_lease")
            if not {"origin", "owner", "gpu_index"} <= columns:
                from . import migrations as library_migrations

                library_migrations.ensure_gpu_lease_columns(db)
            db.execute(
                """INSERT INTO gpu_lease(
                       id,job_type,target,vram_mb,mode,preemptible,state,
                       lease_token,lease_expires_at,heartbeat_at,created_at,
                       origin,owner,gpu_index)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    lease_id,
                    request.job_type,
                    request.target,
                    request.vram_mb,
                    request.mode,
                    int(request.preemptible),
                    "active",
                    grant.lease_token,
                    grant.expires_at,
                    now,
                    stamp,
                    "http",
                    actor,
                    request.gpu_index,
                ),
            )
        _append_gpu_lease_event(
            db,
            "gpu.lease.acquired",
            lease_id,
            {
                "lease_id": lease_id,
                "job_type": request.job_type,
                "target": request.target,
                "vram_mb": request.vram_mb,
                "mode": request.mode,
                "preemptible": request.preemptible,
                "gpu_index": request.gpu_index,
                "ttl_sec": ttl,
                "origin": "http",
                "owner": actor,
                "lease_expires_at": grant.expires_at,
                "actor": actor,
            },
        )
        row = db.execute("SELECT * FROM gpu_lease WHERE id=?", (lease_id,)).fetchone()
    except Exception:
        # Never leave an in-memory lease behind when persistence fails.
        manager.release(grant.lease_token)
        raise
    entry = _gpu_lease_entry(row, now) if row is not None else {
        "id": lease_id,
        "job_type": request.job_type,
        "target": request.target,
        "vram_mb": request.vram_mb,
        "mode": request.mode,
        "preemptible": request.preemptible,
        "gpu_index": request.gpu_index,
        "origin": "http",
        "owner": actor,
        "state": "active",
        "expired": False,
        "lease_expires_at": grant.expires_at,
        "heartbeat_at": now,
        "created_at": stamp,
        "lease_token_present": True,
    }
    entry["ttl_sec"] = ttl
    return entry


def release_gpu_lease(
    state,
    db,
    lease_id: str,
    *,
    actor: str | None = None,
    is_admin: bool = False,
) -> dict[str, Any]:
    """Release an HTTP-requested GPU lease (owner or admin only).

    Bridge/training/legacy rows are deliberately not releasable through this
    endpoint; their own lifecycle owns the lease.  Releasing an already
    released HTTP lease is idempotent.
    """

    if not isinstance(lease_id, str) or not GPU_LEASE_ID_RE.fullmatch(lease_id):
        raise Error("gpu_lease_not_found", 404, lease_id=lease_id)
    if not repository.table_exists(db, "gpu_lease"):
        raise Error("gpu_lease_not_found", 404, lease_id=lease_id)
    row = db.execute("SELECT * FROM gpu_lease WHERE id=?", (lease_id,)).fetchone()
    if row is None:
        raise Error("gpu_lease_not_found", 404, lease_id=lease_id)
    data = dict(row)
    origin = data.get("origin")
    if not lease_id.startswith("gl_") or origin != "http":
        raise Error(
            "gpu_lease_not_releasable",
            403,
            lease_id=lease_id,
            reason="only HTTP-created leases can be released via this endpoint",
        )
    owner = data.get("owner")
    if not is_admin and owner != actor:
        raise Error(
            "gpu_lease_forbidden",
            403,
            lease_id=lease_id,
            reason="only the lease owner or an admin can release this lease",
        )
    already_released = str(data.get("state") or "").strip().lower() == "released"
    token = data.get("lease_token")
    was_active = False
    generation = getattr(state, "generation", None) if state is not None else None
    manager = getattr(generation, "gpu_manager", None)
    if manager is not None and token:
        try:
            was_active = token in manager.active
            manager.release(token)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("failed to release GPU lease token for %s: %s", lease_id, exc)
    now = time.time()
    if not already_released or data.get("state") != "released":
        db.execute(
            "UPDATE gpu_lease SET state='released', heartbeat_at=? WHERE id=?",
            (now, lease_id),
        )
    if not already_released:
        _append_gpu_lease_event(
            db,
            "gpu.lease.released",
            lease_id,
            {
                "lease_id": lease_id,
                "job_type": data.get("job_type"),
                "target": data.get("target"),
                "origin": origin,
                "owner": owner,
                "was_active": was_active,
                "actor": actor,
            },
        )
    updated = db.execute(
        "SELECT * FROM gpu_lease WHERE id=?", (lease_id,)
    ).fetchone()
    entry = _gpu_lease_entry(updated, now)
    entry["released"] = True
    entry["already_released"] = already_released
    entry["was_active"] = was_active
    return entry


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


def parse_gpu_process_csv(stdout: str) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Parse ``nvidia-smi --query-compute-apps=pid,process_name,used_memory``.

    Returns ``(processes, error)``. Empty output means "no compute apps" and
    returns an empty list (not an error); a malformed line fails the whole
    parse so no partial process list is ever fabricated.
    """

    processes: list[dict[str, Any]] = []
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    for line in lines:
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < len(GPU_PROCESS_QUERY_FIELDS):
            return None, f"expected {len(GPU_PROCESS_QUERY_FIELDS)} columns, got {len(parts)}"
        try:
            pid = int(parts[0])
        except ValueError:
            return None, "invalid pid"
        name = ",".join(parts[1:-1]).strip()
        if not name:
            return None, "missing process name"
        used_memory = _parse_optional_number(parts[-1])
        processes.append(
            {
                "pid": pid,
                "process_name": name[:240],
                "used_memory_mb": used_memory,
            }
        )
        if len(processes) >= MAX_GPU_PROCESSES:
            break
    return processes, None


def _gpu_unknown_result(reason: str, detail: str | None = None) -> dict[str, Any]:
    return {
        "status": "unknown",
        "source": "nvidia-smi",
        "read_only": True,
        "gpus": [],
        "count": 0,
        "reason": reason,
        "detail": detail,
        "processes": [],
        "process_count": 0,
        "processes_reason": None,
        "checked_at": now_iso(),
    }


def _gpu_probe_kwargs(timeout: float) -> dict[str, Any]:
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
    return kwargs


def _probe_gpu_processes(
    executable: str, timeout: float
) -> tuple[list[dict[str, Any]], str | None]:
    """Query per-process GPU memory; failures never fail the GPU probe."""

    argv = [
        executable,
        "--query-compute-apps=" + ",".join(GPU_PROCESS_QUERY_FIELDS),
        "--format=" + GPU_CSV_FORMAT,
    ]
    try:
        proc = subprocess.run(argv, **_gpu_probe_kwargs(timeout))
    except subprocess.TimeoutExpired:
        return [], "nvidia_smi_timeout"
    except FileNotFoundError:
        return [], "nvidia_smi_not_found"
    except (PermissionError, OSError):
        return [], "nvidia_smi_unavailable"
    returncode = getattr(proc, "returncode", None)
    stdout = getattr(proc, "stdout", "") or ""
    stderr = getattr(proc, "stderr", "") or ""
    if returncode != 0:
        detail = _first_line(stderr) or _first_line(stdout) or f"exit code {returncode}"
        return [], f"nvidia_smi_failed: {detail}"[:MAX_GPU_DETAIL_CHARS]
    if not stdout.strip():
        return [], None
    processes, error = parse_gpu_process_csv(stdout)
    if processes is None:
        return [], f"invalid_output: {error}"[:MAX_GPU_DETAIL_CHARS]
    return processes, None


def _run_gpu_probe(executable: str, timeout: float) -> dict[str, Any]:
    result = _gpu_unknown_result("unknown")
    argv = [
        executable,
        "--query-gpu=" + ",".join(GPU_QUERY_FIELDS),
        "--format=" + GPU_CSV_FORMAT,
    ]
    kwargs = _gpu_probe_kwargs(timeout)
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
    processes, processes_reason = _probe_gpu_processes(executable, timeout)
    result["status"] = "available"
    result["reason"] = None
    result["detail"] = None
    result["gpus"] = gpus
    result["count"] = len(gpus)
    result["processes"] = processes
    result["process_count"] = len(processes)
    result["processes_reason"] = processes_reason
    return result


def gpu_metrics(state=None, *, data_root: Path | str | None = None) -> dict[str, Any]:
    """Read-only live GPU utilization/memory via ``nvidia-smi``.

    Never fabricates readings: missing binary, unsupported platform, timeout,
    non-zero exit, empty output or unparseable output all return
    ``status="unknown"`` with a reason and an empty ``gpus`` list.

    Successful/unavailable probes are cached for ``TELA_GPU_METRICS_TTL``
    seconds (default 1.5s, ``0`` disables) and serialized with a lock so
    concurrent pollers share one ``nvidia-smi`` subprocess (singleflight).

    Each fresh ``status="available"`` probe (never a cache hit, never an
    unknown result) is appended to ``<data_root>/logs/gpu-metrics-history.jsonl``
    when ``data_root`` is provided; history failures never break the probe.
    Per-process memory comes from a second fixed ``--query-compute-apps``
    invocation; if that query fails the GPU reading is still returned with
    ``processes: []`` and ``processes_reason`` set.
    """

    if not _gpu_metrics_enabled():
        return _gpu_unknown_result("disabled")
    executable = _find_nvidia_smi()
    if executable is None:
        return _gpu_unknown_result(
            "unsupported_platform" if sys.platform == "darwin" else "nvidia_smi_not_found"
        )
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
    if data_root is not None and result.get("status") == "available":
        try:
            record_gpu_sample(data_root, result)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("failed to record GPU history sample: %s", exc)
    return result


def _gpu_history_settings() -> tuple[float, int]:
    retention = _env_float_clamped(
        GPU_HISTORY_RETENTION_ENV,
        DEFAULT_GPU_HISTORY_RETENTION_HOURS,
        MIN_GPU_HISTORY_RETENTION_HOURS,
        MAX_GPU_HISTORY_RETENTION_HOURS,
    )
    max_samples = _env_int_clamped(
        GPU_HISTORY_MAX_SAMPLES_ENV,
        DEFAULT_GPU_HISTORY_MAX_SAMPLES,
        1,
        MAX_GPU_HISTORY_MAX_SAMPLES,
    )
    return retention, max_samples


def _gpu_history_min_interval() -> float:
    return _env_float_clamped(
        GPU_HISTORY_MIN_INTERVAL_ENV,
        DEFAULT_GPU_HISTORY_MIN_INTERVAL_SEC,
        0.0,
        MAX_GPU_HISTORY_MIN_INTERVAL_SEC,
    )


def _history_file_path(
    root: Path, relative: str, field: str, *, create: bool = True
) -> Path:
    _, resolved = paths.resolve_inside(root, relative, field=field)
    if create:
        resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def _read_jsonl(path: Path, *, max_bytes: int = 8 * 1024 * 1024) -> list[dict[str, Any]]:
    try:
        if not path.is_file():
            return []
        stat = path.stat()
        if stat.st_size <= 0:
            return []
        if stat.st_size > max_bytes:
            # Keep the newest tail when the file unexpectedly grew very large.
            with path.open("rb") as handle:
                handle.seek(-max_bytes, os.SEEK_END)
                raw = handle.read().decode("utf8", errors="replace")
            lines = raw.splitlines()[1:]
        else:
            lines = path.read_text(encoding="utf8").splitlines()
    except OSError:
        return []
    items: list[dict[str, Any]] = []
    for line in lines:
        text = line.strip()
        if not text:
            continue
        try:
            doc = json.loads(text)
        except ValueError:
            continue
        if isinstance(doc, dict):
            items.append(doc)
    return items


def _write_jsonl_atomic(path: Path, entries: list[dict[str, Any]]) -> None:
    payload = "".join(
        json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
        for entry in entries
    )
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(payload, encoding="utf8")
    os.replace(temp, path)


def _gpu_sample_from_result(result: dict[str, Any], *, epoch: float) -> dict[str, Any]:
    gpus = []
    for gpu in result.get("gpus") or []:
        if not isinstance(gpu, dict):
            continue
        gpus.append(
            {
                "index": gpu.get("index"),
                "name": gpu.get("name"),
                "utilization_percent": gpu.get("utilization_percent"),
                "memory_used_mb": gpu.get("memory_used_mb"),
                "memory_total_mb": gpu.get("memory_total_mb"),
                "memory_used_percent": gpu.get("memory_used_percent"),
                "temperature_c": gpu.get("temperature_c"),
            }
        )
    processes = []
    for proc in (result.get("processes") or [])[:MAX_GPU_HISTORY_PROCESSES]:
        if not isinstance(proc, dict):
            continue
        processes.append(
            {
                "pid": proc.get("pid"),
                "process_name": proc.get("process_name"),
                "used_memory_mb": proc.get("used_memory_mb"),
            }
        )
    return {
        "ts": _iso_from_epoch(epoch),
        "epoch": round(epoch, 3),
        "source": result.get("source") or "nvidia-smi",
        "gpus": gpus,
        "processes": processes,
    }


def record_gpu_sample(
    data_root: Path | str,
    result: dict[str, Any],
    *,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Append one successful GPU probe to the bounded JSONL history file.

    Writes are throttled to ``TELA_GPU_HISTORY_MIN_INTERVAL_SEC`` (default 10s,
    ``0`` disables) so `/system/gpu` polling cannot flood the history.  When the
    file exceeds ``MAX_GPU_HISTORY_BYTES`` it is compacted by retention window,
    max samples and **bytes** (down to ``GPU_HISTORY_COMPACT_RATIO`` of the cap
    so the next appends do not re-trigger a full rewrite every time).
    """

    if not isinstance(result, dict) or result.get("status") != "available":
        return None
    root = Path(data_root).resolve()
    epoch = time.time() if now is None else float(now)
    retention_hours, max_samples = _gpu_history_settings()
    min_interval = _gpu_history_min_interval()
    sample = _gpu_sample_from_result(result, epoch=epoch)
    cutoff = epoch - retention_hours * 3600.0
    with _GPU_HISTORY_LOCK:
        path = _history_file_path(root, GPU_HISTORY_FILE, "gpu_history")
        key = str(path)
        last_epoch = _GPU_HISTORY_LAST.get(key)
        if (
            min_interval > 0
            and last_epoch is not None
            and 0 <= epoch - last_epoch < min_interval
        ):
            return None
        with path.open("a", encoding="utf8") as handle:
            handle.write(json.dumps(sample, ensure_ascii=False, separators=(",", ":")) + "\n")
        _GPU_HISTORY_LAST[key] = epoch
        try:
            too_big = path.stat().st_size > MAX_GPU_HISTORY_BYTES
        except OSError:
            too_big = False
        if too_big:
            entries = _read_jsonl(path)
            kept = [
                entry
                for entry in entries
                if isinstance(entry.get("epoch"), (int, float))
                and float(entry["epoch"]) >= cutoff
            ]
            if len(kept) > max_samples:
                kept = kept[-max_samples:]
            if not kept:
                kept = [sample]
            # Enforce the byte cap with hysteresis: drop the oldest samples
            # until the file is at most 75% of MAX_GPU_HISTORY_BYTES so the
            # next several appends stay under the cap without a rewrite.
            target_bytes = max(1, int(MAX_GPU_HISTORY_BYTES * GPU_HISTORY_COMPACT_RATIO))
            lines = [
                json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
                for entry in kept
            ]
            total_bytes = sum(len(line.encode("utf8")) + 1 for line in lines)
            while len(kept) > 1 and total_bytes > target_bytes:
                dropped = lines.pop(0)
                kept.pop(0)
                total_bytes -= len(dropped.encode("utf8")) + 1
            _write_jsonl_atomic(path, kept)
    return sample


def _safe_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _stats(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    return {
        "avg": round(sum(values) / len(values), 2),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
        "last": round(values[-1], 2),
    }


def _gpu_history_summary(samples: list[dict[str, Any]]) -> dict[str, Any]:
    per_gpu: dict[int, dict[str, list[float]]] = {}
    names: dict[int, str] = {}
    for sample in samples:
        for gpu in sample.get("gpus") or []:
            if not isinstance(gpu, dict):
                continue
            index = gpu.get("index")
            if not isinstance(index, int):
                continue
            bucket = per_gpu.setdefault(
                index,
                {
                    "utilization_percent": [],
                    "memory_used_mb": [],
                    "memory_used_percent": [],
                    "temperature_c": [],
                },
            )
            if isinstance(gpu.get("name"), str):
                names[index] = gpu["name"]
            for key in bucket:
                number = _safe_number(gpu.get(key))
                if number is not None:
                    bucket[key].append(number)
    gpus = []
    for index in sorted(per_gpu):
        bucket = per_gpu[index]
        gpus.append(
            {
                "index": index,
                "name": names.get(index),
                "samples": max((len(values) for values in bucket.values()), default=0),
                "utilization_percent": _stats(bucket["utilization_percent"]),
                "memory_used_mb": _stats(bucket["memory_used_mb"]),
                "memory_used_percent": _stats(bucket["memory_used_percent"]),
                "temperature_c": _stats(bucket["temperature_c"]),
            }
        )
    process_totals: dict[tuple[int | None, str | None], dict[str, Any]] = {}
    for sample in samples:
        for proc in sample.get("processes") or []:
            if not isinstance(proc, dict):
                continue
            key = (proc.get("pid"), proc.get("process_name"))
            entry = process_totals.setdefault(
                key,
                {
                    "pid": proc.get("pid"),
                    "process_name": proc.get("process_name"),
                    "samples": 0,
                    "last_used_memory_mb": None,
                    "max_used_memory_mb": None,
                },
            )
            entry["samples"] += 1
            number = _safe_number(proc.get("used_memory_mb"))
            if number is not None:
                entry["last_used_memory_mb"] = round(number, 2)
                previous = entry["max_used_memory_mb"]
                entry["max_used_memory_mb"] = round(
                    max(previous, number) if previous is not None else number, 2
                )
    processes = sorted(
        process_totals.values(),
        key=lambda item: (
            -(item.get("max_used_memory_mb") or 0.0),
            str(item.get("process_name") or ""),
        ),
    )[:32]
    return {
        "gpus": gpus,
        "processes": processes,
        "processes_latest": (
            copy.deepcopy(samples[-1].get("processes") or []) if samples else []
        ),
    }


def gpu_history(
    data_root: Path | str,
    *,
    hours: float | None = None,
    limit: int = 200,
    gpu_index: int | None = None,
) -> dict[str, Any]:
    """Read the GPU metrics time series (bounded retention window)."""

    root = Path(data_root).resolve()
    retention_hours, max_samples = _gpu_history_settings()
    window_hours = (
        retention_hours
        if hours is None
        else min(MAX_GPU_HISTORY_RETENTION_HOURS, max(MIN_GPU_HISTORY_RETENTION_HOURS, float(hours)))
    )
    limit = min(MAX_GPU_HISTORY_LIMIT, max(1, int(limit)))
    now_epoch = time.time()
    cutoff = now_epoch - window_hours * 3600.0
    base: dict[str, Any] = {
        "status": "empty",
        "source": "nvidia-smi",
        "read_only": True,
        "window_hours": round(window_hours, 3),
        "retention_hours": round(retention_hours, 3),
        "max_samples": max_samples,
        "gpu_index": gpu_index,
        "count": 0,
        "total": 0,
        "stored": 0,
        "samples": [],
        "latest": None,
        "summary": {"gpus": [], "processes": [], "processes_latest": []},
        "checked_at": now_iso(),
    }
    try:
        path = _history_file_path(root, GPU_HISTORY_FILE, "gpu_history", create=False)
    except Error:
        return base
    entries = _read_jsonl(path)
    base["stored"] = len(entries)
    if not entries:
        return base
    window: list[dict[str, Any]] = []
    for entry in entries:
        epoch = _safe_number(entry.get("epoch"))
        if epoch is None or epoch < cutoff:
            continue
        gpus = entry.get("gpus")
        if not isinstance(gpus, list):
            continue
        if gpu_index is not None:
            filtered = [
                gpu
                for gpu in gpus
                if isinstance(gpu, dict) and gpu.get("index") == gpu_index
            ]
            if not filtered:
                continue
            entry = {**entry, "gpus": filtered, "count": len(filtered)}
        window.append(entry)
    window.sort(key=lambda item: float(item.get("epoch") or 0.0))
    base["total"] = len(window)
    selected = window[-limit:]
    base["samples"] = selected
    base["count"] = len(selected)
    base["latest"] = copy.deepcopy(selected[-1]) if selected else None
    base["summary"] = _gpu_history_summary(selected)
    if selected:
        base["status"] = "available"
    return base


# ---------------------------------------------------------------------------
# Admin-triggered execution: C: zero-write scan / daily backup
# ---------------------------------------------------------------------------
#
# Unlike the read-only GET endpoints above, these runs execute the existing
# PowerShell ops scripts under ``scripts/windows`` as fixed argv (never a
# shell string): arguments are limited to safe, validated request fields, the
# request returns immediately (202) and the subprocess runs in a background
# thread with a timeout.  Every run records a JSON receipt under
# ``<data_root>/logs/ops-runs/<run_id>.json`` and is queryable through
# ``GET /system/ops/runs`` / ``GET /system/ops/runs/{run_id}``.
#
# Concurrency: the per-kind lock lives in this process (and the in-memory
# registry is capped at ``MAX_OPS_RUNS``).  The app is deployed as a single
# uvicorn worker per ``data_root`` (SQLite is single-writer as well); running
# multiple workers against the same data root is not supported, and startup
# recovery marks any leftover ``running`` receipt as ``interrupted``.

OPS_RUNS_DIR = "logs/ops-runs"
MAX_OPS_RUNS = 50
MAX_OPS_RECEIPTS_PER_KIND = 50
MAX_OPS_RECEIPT_SCAN = 400
MAX_OPS_OUTPUT_CHARS = 4000
MAX_OPS_RECEIPT_BYTES = 64 * 1024
MAX_OPS_ERROR_CHARS = 500
DEFAULT_CSCAN_TIMEOUT = 900.0
DEFAULT_BACKUP_TIMEOUT = 1800.0
MIN_OPS_TIMEOUT = 1.0
MAX_OPS_TIMEOUT = 21600.0
OPS_KINDS = ("c_scan", "backup")
OPS_SCRIPTS = {"c_scan": "zero-c-scan.ps1", "backup": "backup-tela-workbench.ps1"}
OPS_SCRIPT_ENV = {"c_scan": "TELA_CSCAN_SCRIPT", "backup": "TELA_BACKUP_SCRIPT"}
OPS_TIMEOUT_ENV = {"c_scan": "TELA_CSCAN_TIMEOUT", "backup": "TELA_BACKUP_TIMEOUT"}
OPS_TIMEOUT_STATE_ATTR = {"c_scan": "ops_cscan_timeout", "backup": "ops_backup_timeout"}
OPS_TIMEOUT_DEFAULT = {"c_scan": DEFAULT_CSCAN_TIMEOUT, "backup": DEFAULT_BACKUP_TIMEOUT}
POWERSHELL_ENV = "TELA_POWERSHELL"
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")

_MODULE_OPS_REGISTRY: dict[str, Any] = {
    "runs": {},
    "active": {},
    "lock": threading.Lock(),
}


def _ops_registry(state) -> dict[str, Any]:
    if state is None:
        return _MODULE_OPS_REGISTRY
    registry = getattr(state, "ops_run_registry", None)
    if isinstance(registry, dict) and {"runs", "active", "lock"} <= set(registry):
        return registry
    registry = {"runs": {}, "active": {}, "lock": threading.Lock()}
    try:
        state.ops_run_registry = registry
    except Exception:  # pragma: no cover - defensive for exotic state objects
        return _MODULE_OPS_REGISTRY
    return registry


def _powershell_executable() -> str:
    override = (os.getenv(POWERSHELL_ENV) or "").strip()
    if override:
        return override
    return "powershell.exe" if os.name == "nt" else "pwsh"


def _op_timeout(kind: str, state) -> float:
    override = getattr(state, OPS_TIMEOUT_STATE_ATTR[kind], None) if state is not None else None
    value: float | None = None
    if override is not None:
        try:
            value = float(override)
        except (TypeError, ValueError):
            value = None
    if value is None:
        raw = (os.getenv(OPS_TIMEOUT_ENV[kind]) or "").strip()
        if raw:
            try:
                value = float(raw)
            except ValueError:
                value = None
    if value is None or value != value or value in (float("inf"), float("-inf")):
        value = OPS_TIMEOUT_DEFAULT[kind]
    return min(MAX_OPS_TIMEOUT, max(MIN_OPS_TIMEOUT, value))


def resolve_ops_script(kind: str, data_root: Path | str) -> Path:
    """Locate a fixed Windows ops script (never accepts arbitrary script names)."""

    name = OPS_SCRIPTS[kind]
    override = (os.getenv(OPS_SCRIPT_ENV[kind]) or "").strip()
    if override:
        candidate = Path(override)
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            pass
        raise Error("ops_script_not_found", 503, script=name, searched=[override])
    # Only the app/repo bundle is trusted: in a deployment this resolves to
    # <data_root>/app/scripts/windows (ops.py lives in
    # <data_root>/app/backend/app/library/ops.py).  <data_root>/scripts and
    # other writable data_root locations are intentionally NOT searched so a
    # stray write under data_root cannot plant an admin-executed script.
    repo_root = Path(__file__).resolve().parents[3]
    candidates = (repo_root / "scripts" / "windows" / name,)
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            continue
    raise Error(
        "ops_script_not_found",
        503,
        script=name,
        searched=[str(candidate) for candidate in candidates],
    )


def _ops_argv(kind: str, script: Path, root: Path, params: dict[str, Any]) -> list[str]:
    argv = [
        _powershell_executable(),
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-Root",
        str(root),
    ]
    if kind == "c_scan":
        argv.extend(["-Hours", str(int(params.get("hours", 24)))])
        argv.extend(["-MaxList", str(int(params.get("max_list", 100)))])
        if not params.get("update_baseline"):
            argv.append("-NoBaselineUpdate")
    else:
        if params.get("force"):
            argv.append("-Force")
        if params.get("verify_only"):
            argv.append("-VerifyOnly")
    return argv


def _scrub_output(text: Any, *, limit: int = MAX_OPS_OUTPUT_CHARS) -> str | None:
    if text is None:
        return None
    value = str(text).replace("\r\n", "\n").replace("\r", "\n")
    if len(value) > limit:
        value = value[-limit:]
    return scrub(value)


def _extract_backup_receipt(stdout: str) -> str | None:
    for line in (stdout or "").splitlines():
        text = line.strip()
        if text.startswith("receipt="):
            value = text[len("receipt=") :].strip()
            return value[:500] or None
    return None


def _classify_ops_result(
    kind: str, returncode: int | None, timed_out: bool, stdout: str
) -> tuple[str, str, str | None]:
    """Map script exit codes / output to ``(status, outcome, error)``."""

    if timed_out:
        return "timeout", "timeout", "timeout"
    if kind == "c_scan":
        if returncode == 0:
            outcome = "findings" if "VERDICT: FOUND" in stdout else "clean"
            return "completed", outcome, None
        if returncode == 2:
            return "completed", "findings", None
        return "failed", "error", f"scan exited with code {returncode}"
    if returncode == 0:
        if "RESULT: SKIP" in stdout:
            return "completed", "skipped", None
        if "RESULT: DEGRADED" in stdout:
            return "failed", "degraded", "backup degraded"
        return "completed", "completed", None
    if "RESULT: DEGRADED" in stdout:
        return "failed", "degraded", "backup degraded"
    return "failed", "error", f"backup exited with code {returncode}"


def _receipt_kind_prefix(kind: str) -> str:
    return f"{kind.replace('_', '-')}-"


def _prune_run_receipts(
    root: Path, kind: str, *, keep: int | None = None
) -> int:
    """Keep only the newest ``keep`` receipts for one kind (best effort)."""

    limit = MAX_OPS_RECEIPTS_PER_KIND if keep is None else max(1, int(keep))
    try:
        _, directory = paths.resolve_inside(root, OPS_RUNS_DIR, field="ops-runs")
    except Error:
        return 0
    if not directory.is_dir():
        return 0
    prefix = _receipt_kind_prefix(kind)
    try:
        entries = [
            item
            for item in directory.iterdir()
            if item.is_file()
            and item.name.startswith(prefix)
            and item.name.endswith(".json")
        ]
    except OSError:
        return 0

    def _stamp(item: Path) -> tuple[float, str]:
        try:
            return (item.stat().st_mtime, item.name)
        except OSError:
            return (0.0, item.name)

    entries.sort(key=_stamp, reverse=True)
    removed = 0
    for stale in entries[limit:]:
        try:
            stale.unlink()
            removed += 1
        except OSError:
            continue
    return removed


def _write_run_receipt(root: Path, record: dict[str, Any], *, prune: bool = True) -> str:
    relative = f"{OPS_RUNS_DIR}/{record['run_id']}.json"
    rel, path = paths.resolve_inside(root, relative, field="ops_runs")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(scrub(record), ensure_ascii=False, indent=2, sort_keys=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(payload, encoding="utf8")
    os.replace(temp, path)
    if prune:
        try:
            _prune_run_receipts(root, str(record.get("kind") or ""))
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "failed to prune ops receipts for %s: %s", record.get("run_id"), exc
            )
    return rel


def _load_run_receipts(root: Path, kind: str | None = None) -> list[dict[str, Any]]:
    try:
        _, directory = paths.resolve_inside(root, OPS_RUNS_DIR, field="ops-runs")
    except Error:
        return []
    if not directory.is_dir():
        return []
    prefix = _receipt_kind_prefix(kind) if kind else None
    try:
        entries = [
            item
            for item in directory.iterdir()
            if item.name.endswith(".json")
            and (prefix is None or item.name.startswith(prefix))
        ]
    except OSError:
        return []

    def _stamp(item: Path) -> tuple[float, str]:
        try:
            return (item.stat().st_mtime, item.name)
        except OSError:
            return (0.0, item.name)

    # Newest first by mtime; filter by kind before truncating so one kind can
    # never crowd out another (e.g. many c-scan receipts hiding backup history).
    entries.sort(key=_stamp, reverse=True)
    receipts: list[dict[str, Any]] = []
    for entry in entries[:MAX_OPS_RECEIPT_SCAN]:
        try:
            _, resolved = paths.resolve_inside(
                root, f"{OPS_RUNS_DIR}/{entry.name}", field="ops-runs"
            )
            if not resolved.is_file() or resolved.stat().st_size > MAX_OPS_RECEIPT_BYTES:
                continue
            doc = json.loads(resolved.read_text(encoding="utf8"))
        except (Error, OSError, UnicodeDecodeError, ValueError):
            continue
        if isinstance(doc, dict) and isinstance(doc.get("run_id"), str):
            receipts.append(scrub(doc))
    return receipts


def recover_interrupted_runs(data_root: Path | str) -> int:
    """Mark leftover ``running`` receipts as interrupted on startup.

    A daemon run thread dies with the process; without this a restart would
    leave an eternally ``running`` receipt (and lose the record of the child).
    """

    root = Path(data_root).resolve()
    recovered = 0
    kinds: set[str] = set()
    for receipt in _load_run_receipts(root):
        if receipt.get("status") != "running":
            continue
        run_id = receipt.get("run_id")
        if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
            continue
        updated = dict(receipt)
        updated["status"] = "failed"
        updated["outcome"] = "interrupted"
        updated["error"] = (
            updated.get("error")
            or "interrupted: backend restarted while run was in progress"
        )
        updated["finished_at"] = updated.get("finished_at") or now_iso()
        try:
            # Defer pruning until all interrupted receipts are rewritten so a
            # large backlog cannot be pruned and then re-created mid-loop.
            _write_run_receipt(root, updated, prune=False)
            recovered += 1
            if isinstance(updated.get("kind"), str):
                kinds.add(updated["kind"])
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("failed to mark ops run %s interrupted: %s", run_id, exc)
    for kind in kinds:
        try:
            _prune_run_receipts(root, kind)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("failed to prune ops receipts for %s: %s", kind, exc)
    return recovered


def _invoke_ops_runner(state, argv: list[str], timeout: float, root: Path):
    runner = getattr(state, "ops_runner", None) if state is not None else None
    if runner is not None:
        return runner(argv, timeout=timeout, data_root=root)
    from ..core import guards
    from ..jobs import subprocess_runner

    env = guards.build_env(root, {})
    return subprocess_runner.run_process(
        argv,
        env=env,
        inherit_env=True,
        cwd=str(root),
        timeout=timeout,
        max_output=1_000_000,
    )


_CSCAN_SCAN_RE = re.compile(
    r"Scan:\s*([\d,]+)\s+dirs,\s*([\d,]+)\s+files,\s*([\d,]+)\s+errors,\s*elapsed=([\d.]+)s"
)
_CSCAN_VERDICT_RE = re.compile(r"^VERDICT:\s*([A-Za-z_]+)\b\s*(.*)$")
_CSCAN_FOUND_COUNT_RE = re.compile(r"(\d[\d,]*)\s*個檔案")
_CSCAN_FINDING_RE = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(\d+)\s+(.+?)\s*$"
)
_CSCAN_NOW_RE = re.compile(r"^\s*Now\s*:\s*(.+?)\s*$")
_CSCAN_SINCE_RE = re.compile(r"^\s*Since\s*:\s*(.+?)\s*$")
_CSCAN_MODE_RE = re.compile(r"^\s*Mode\s*:\s*(.+?)\s*$")


def _parse_int_text(value: str) -> int | None:
    try:
        return int(value.replace(",", ""))
    except (TypeError, ValueError):
        return None


def parse_c_scan_output(stdout: str) -> dict[str, Any]:
    """Parse the human-readable ``zero-c-scan.ps1`` stdout into structured data.

    Tolerant by design: unknown/failed runs may only print a verdict or
    nothing at all; missing fields stay ``None`` instead of being invented.
    """

    parsed: dict[str, Any] = {
        "verdict": None,
        "verdict_line": None,
        "findings_count": None,
        "findings": [],
        "findings_truncated": False,
        "dirs_scanned": None,
        "files_scanned": None,
        "errors": None,
        "elapsed_sec": None,
        "mode": None,
        "since": None,
        "scanned_at": None,
        "baseline_updated": False,
    }
    text = stdout or ""
    machine: dict[str, Any] = {}
    for raw_line in text.splitlines():
        stripped_line = raw_line.strip()
        if stripped_line.startswith("RESULT_JSON:"):
            try:
                doc = json.loads(stripped_line[len("RESULT_JSON:") :].strip())
            except ValueError:
                doc = None
            if isinstance(doc, dict):
                machine = doc
            break
    scan_match = _CSCAN_SCAN_RE.search(text)
    if scan_match:
        parsed["dirs_scanned"] = _parse_int_text(scan_match.group(1))
        parsed["files_scanned"] = _parse_int_text(scan_match.group(2))
        parsed["errors"] = _parse_int_text(scan_match.group(3))
        try:
            parsed["elapsed_sec"] = float(scan_match.group(4))
        except ValueError:
            parsed["elapsed_sec"] = None
    finding_rows: list[dict[str, Any]] = []
    in_findings = False
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if "掃描視窗內檔案" in stripped and stripped.startswith("---"):
            in_findings = True
            continue
        verdict_match = _CSCAN_VERDICT_RE.match(stripped)
        if verdict_match:
            in_findings = False
            parsed["verdict"] = verdict_match.group(1).lower()
            parsed["verdict_line"] = stripped[:MAX_CSCAN_VERDICT_CHARS]
            count_match = _CSCAN_FOUND_COUNT_RE.search(verdict_match.group(2) or stripped)
            if count_match:
                parsed["findings_count"] = _parse_int_text(count_match.group(1))
            continue
        if in_findings:
            if stripped.startswith("..."):
                parsed["findings_truncated"] = True
                continue
            finding_match = _CSCAN_FINDING_RE.match(raw_line)
            if finding_match:
                size = _parse_int_text(finding_match.group(2))
                finding_rows.append(
                    {
                        "modified_at": finding_match.group(1),
                        "size_bytes": size,
                        "path": finding_match.group(3)[:1000],
                    }
                )
            continue
        if parsed["mode"] is None:
            mode_match = _CSCAN_MODE_RE.match(raw_line)
            if mode_match:
                parsed["mode"] = mode_match.group(1)[:120]
                continue
        if parsed["since"] is None:
            since_match = _CSCAN_SINCE_RE.match(raw_line)
            if since_match:
                parsed["since"] = since_match.group(1)[:160]
                continue
        if parsed["scanned_at"] is None:
            now_match = _CSCAN_NOW_RE.match(raw_line)
            if now_match:
                parsed["scanned_at"] = now_match.group(1)[:80]
                continue
        if "baseline 已更新" in stripped:
            parsed["baseline_updated"] = True
    if machine:
        verdict = machine.get("verdict")
        if isinstance(verdict, str) and verdict.strip():
            parsed["verdict"] = verdict.strip().lower()
        for key in ("dirs_scanned", "files_scanned", "errors"):
            value = machine.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                parsed[key] = value
        for key in ("findings_count", "recent"):
            value = machine.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                parsed["findings_count"] = value
                break
        elapsed_machine = _safe_number(machine.get("elapsed_sec"))
        if elapsed_machine is not None:
            parsed["elapsed_sec"] = elapsed_machine
        if isinstance(machine.get("baseline_updated"), bool):
            parsed["baseline_updated"] = machine["baseline_updated"]
        for key, limit in (("mode", 120), ("since", 160), ("scanned_at", 80)):
            value = machine.get(key)
            if isinstance(value, str) and value.strip():
                parsed[key] = value.strip()[:limit]
    if len(finding_rows) > MAX_CSCAN_HISTORY_FINDINGS:
        parsed["findings_truncated"] = True
        finding_rows = finding_rows[:MAX_CSCAN_HISTORY_FINDINGS]
    parsed["findings"] = finding_rows
    if parsed["findings_count"] is None:
        if parsed["verdict"] == "clean":
            parsed["findings_count"] = 0
        elif finding_rows:
            parsed["findings_count"] = len(finding_rows)
    return parsed


def _cscan_thresholds() -> tuple[int, bool]:
    threshold = _env_int_clamped(
        CSCAN_ALERT_THRESHOLD_ENV,
        DEFAULT_CSCAN_ALERT_THRESHOLD,
        0,
        MAX_CSCAN_ALERT_THRESHOLD,
    )
    alert_on_new = _env_flag(CSCAN_ALERT_NEW_FINDINGS_ENV, True)
    return threshold, alert_on_new


def _cscan_finding_paths(entry: dict[str, Any] | None) -> set[str]:
    if not isinstance(entry, dict):
        return set()
    paths: set[str] = set()
    for finding in entry.get("findings") or []:
        if isinstance(finding, dict) and isinstance(finding.get("path"), str):
            paths.add(finding["path"])
    return paths


def _cscan_diff(
    previous: dict[str, Any] | None, current: dict[str, Any]
) -> dict[str, Any]:
    current_paths = _cscan_finding_paths(current)
    current_count = current.get("findings_count")
    diff: dict[str, Any] = {
        "previous_run_id": None,
        "previous_at": None,
        "first_scan": previous is None,
        "baseline": previous is None,
        "complete": True,
        "findings_delta": None,
        "new_findings": [],
        "resolved_findings": [],
        "new_findings_count": 0,
        "resolved_findings_count": 0,
        "retained_findings_count": 0,
        "previous_findings_count": None,
        "current_findings_count": current_count,
    }
    if previous is None:
        return diff
    previous_paths = _cscan_finding_paths(previous)
    new_paths = sorted(current_paths - previous_paths)
    resolved_paths = sorted(previous_paths - current_paths)
    retained = current_paths & previous_paths
    previous_count = previous.get("findings_count")
    delta = None
    if isinstance(current_count, int) and isinstance(previous_count, int):
        delta = current_count - previous_count
    previous_complete = (
        isinstance(previous_count, int) and previous_count <= len(previous_paths)
    ) or previous_count is None
    current_complete = (
        isinstance(current_count, int) and current_count <= len(current_paths)
    ) or current_count is None
    diff.update(
        {
            "previous_run_id": previous.get("run_id") or previous.get("id"),
            "previous_at": previous.get("finished_at") or previous.get("recorded_at"),
            "complete": bool(previous_complete and current_complete),
            "findings_delta": delta,
            "new_findings": new_paths[:MAX_CSCAN_HISTORY_FINDINGS],
            "resolved_findings": resolved_paths[:MAX_CSCAN_HISTORY_FINDINGS],
            "new_findings_count": len(new_paths),
            "resolved_findings_count": len(resolved_paths),
            "retained_findings_count": len(retained),
            "previous_findings_count": previous_count,
        }
    )
    return diff


def _cscan_alerts(entry: dict[str, Any], diff: dict[str, Any]) -> list[dict[str, Any]]:
    threshold, alert_on_new = _cscan_thresholds()
    alerts: list[dict[str, Any]] = []
    status = entry.get("status")
    if status == "timeout":
        alerts.append(
            {
                "code": "scan_timeout",
                "severity": "error",
                "message": "C: scan timed out before producing a verdict",
                "details": {"timeout_sec": entry.get("timeout_sec")},
            }
        )
    elif status == "failed":
        alerts.append(
            {
                "code": "scan_failed",
                "severity": "error",
                "message": "C: scan failed",
                "details": {"error": entry.get("error"), "returncode": entry.get("returncode")},
            }
        )
    elif status == "completed":
        count = entry.get("findings_count")
        if isinstance(count, int) and count > threshold:
            alerts.append(
                {
                    "code": "findings_threshold_exceeded",
                    "severity": "warning",
                    "message": (
                        f"C: scan found {count} file(s) in the scan window "
                        f"(threshold {threshold})"
                    ),
                    "details": {"findings_count": count, "threshold": threshold},
                }
            )
        if entry.get("verdict") == "found" and count is None:
            alerts.append(
                {
                    "code": "findings_count_missing",
                    "severity": "warning",
                    "message": (
                        "C: scan verdict was FOUND but no finding count could be "
                        "parsed (script output format changed?)"
                    ),
                    "details": {
                        "verdict": entry.get("verdict"),
                        "verdict_line": entry.get("verdict_line"),
                    },
                }
            )
        if alert_on_new and not diff.get("baseline") and diff.get("new_findings_count", 0) > 0:
            alerts.append(
                {
                    "code": "new_findings",
                    "severity": "warning",
                    "message": (
                        f"{diff['new_findings_count']} new C: path(s) not present in the "
                        "previous scan"
                    ),
                    "details": {
                        "count": diff["new_findings_count"],
                        "sample": diff.get("new_findings", [])[:10],
                        "previous_run_id": diff.get("previous_run_id"),
                        "complete": diff.get("complete"),
                    },
                }
            )
        stats = entry.get("stats") or {}
        errors = stats.get("errors")
        if isinstance(errors, int) and errors > 0:
            alerts.append(
                {
                    "code": "scan_errors",
                    "severity": "info",
                    "message": f"scan skipped {errors} unreadable directorie(s)/file(s)",
                    "details": {"errors": errors},
                }
            )
    return alerts


def record_c_scan_result(
    data_root: Path | str,
    run_record: dict[str, Any],
    stdout: str,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Append one c-scan history entry (with diff + alerts) to JSONL storage."""

    root = Path(data_root).resolve()
    parsed = parse_c_scan_output(stdout)
    recorded_at = _iso_from_epoch(time.time() if now is None else float(now))
    findings = parsed["findings"]
    entry: dict[str, Any] = {
        "id": run_record.get("run_id"),
        "run_id": run_record.get("run_id"),
        "kind": "c_scan",
        "recorded_at": recorded_at,
        "started_at": run_record.get("started_at"),
        "finished_at": run_record.get("finished_at"),
        "duration_sec": run_record.get("duration_sec"),
        "status": run_record.get("status"),
        "outcome": run_record.get("outcome"),
        "returncode": run_record.get("returncode"),
        "timed_out": bool(run_record.get("timed_out", False)),
        "error": run_record.get("error"),
        "actor": run_record.get("actor"),
        "params": copy.deepcopy(run_record.get("params") or {}),
        "verdict": parsed["verdict"],
        "verdict_line": parsed["verdict_line"],
        "mode": parsed["mode"],
        "since": parsed["since"],
        "scanned_at": parsed["scanned_at"],
        "baseline_updated": parsed["baseline_updated"],
        "stats": {
            "dirs_scanned": parsed["dirs_scanned"],
            "files_scanned": parsed["files_scanned"],
            "errors": parsed["errors"],
            "elapsed_sec": parsed["elapsed_sec"],
        },
        "findings_count": parsed["findings_count"],
        "findings": findings,
        "findings_truncated": parsed["findings_truncated"],
    }
    with _CSCAN_HISTORY_LOCK:
        path = _history_file_path(root, CSCAN_HISTORY_FILE, "cscan_history")
        existing = [
            item for item in _read_jsonl(path) if isinstance(item.get("run_id"), str)
        ]
        previous = existing[-1] if existing else None
        diff = _cscan_diff(previous, entry)
        entry["diff"] = diff
        alerts = _cscan_alerts(entry, diff)
        entry["alerts"] = alerts
        entry["alert"] = any(
            alert.get("severity") in ("warning", "error", "critical") for alert in alerts
        )
        threshold, alert_on_new = _cscan_thresholds()
        entry["alert_policy"] = {
            "findings_threshold": threshold,
            "alert_on_new_findings": alert_on_new,
        }
        entry = scrub(entry)
        kept = [*existing, entry][-MAX_CSCAN_HISTORY_ENTRIES:]
        lines = [
            json.dumps(item, ensure_ascii=False, separators=(",", ":")) for item in kept
        ]
        total_bytes = sum(len(line.encode("utf8")) + 1 for line in lines)
        while len(kept) > 1 and total_bytes > MAX_CSCAN_HISTORY_BYTES:
            dropped = lines.pop(0)
            kept.pop(0)
            total_bytes -= len(dropped.encode("utf8")) + 1
        _write_jsonl_atomic(path, kept)
    return entry


def _cscan_public_view(
    item: dict[str, Any], *, include_findings: bool
) -> dict[str, Any]:
    """Sanitize one history entry; without ``include_findings`` omit paths."""

    view = scrub(copy.deepcopy(item))
    if include_findings:
        view["findings_included"] = True
        diff = view.get("diff")
        if isinstance(diff, dict):
            diff["paths_omitted"] = False
        return view
    view.pop("findings", None)
    view["findings_included"] = False
    diff = view.get("diff")
    if isinstance(diff, dict):
        diff["new_findings"] = []
        diff["resolved_findings"] = []
        diff["paths_omitted"] = True
    alerts = view.get("alerts")
    if isinstance(alerts, list):
        for alert in alerts:
            if not isinstance(alert, dict):
                continue
            details = alert.get("details")
            if not isinstance(details, dict):
                continue
            if "sample" in details:
                details.pop("sample", None)
                details["sample_omitted"] = True
            for key in ("new_findings", "resolved_findings", "paths"):
                details.pop(key, None)
    return view


def c_scan_history(
    data_root: Path | str,
    *,
    limit: int = 20,
    include_findings: bool = False,
    alerts_only: bool = False,
) -> dict[str, Any]:
    """Read the stored C: scan history (newest first) with latest diff/alerts."""

    root = Path(data_root).resolve()
    limit = min(100, max(1, int(limit)))
    threshold, alert_on_new = _cscan_thresholds()
    base: dict[str, Any] = {
        "status": "empty",
        "entries": [],
        "count": 0,
        "total": 0,
        "alert_entries": 0,
        "latest": None,
        "latest_diff": None,
        "latest_alerts": [],
        "thresholds": {
            "findings_threshold": threshold,
            "alert_on_new_findings": alert_on_new,
        },
        "include_findings": bool(include_findings),
        "paths_included": bool(include_findings),
        "alerts_only": bool(alerts_only),
        "checked_at": now_iso(),
    }
    try:
        path = _history_file_path(root, CSCAN_HISTORY_FILE, "cscan_history", create=False)
    except Error:
        return base
    entries = [
        item
        for item in _read_jsonl(path)
        if isinstance(item.get("run_id"), str)
    ]
    if not entries:
        return base
    entries.reverse()
    total = len(entries)
    alert_entries = sum(1 for item in entries if item.get("alert"))
    filtered = [item for item in entries if item.get("alert")] if alerts_only else entries
    selected = filtered[:limit]
    output = [
        _cscan_public_view(item, include_findings=include_findings)
        for item in selected
    ]
    base.update(
        {
            "status": "available",
            "entries": output,
            "count": len(output),
            "total": total,
            "alert_entries": alert_entries,
            "latest": output[0] if output else None,
        }
    )
    latest_view = _cscan_public_view(entries[0], include_findings=include_findings)
    base["latest_diff"] = latest_view.get("diff")
    base["latest_alerts"] = latest_view.get("alerts") or []
    return base


_ACTIVE_JOB_STATES = ("queued", "running")
_FAILED_JOB_STATES = ("failed", "cancelled", "parked")


def _job_view(row) -> dict[str, Any]:
    data = dict(row)
    return {
        "id": data.get("id"),
        "type": data.get("type"),
        "target": data.get("target"),
        "status": data.get("status"),
        "priority": data.get("priority"),
        "retry_count": data.get("retry_count"),
        "series_id": data.get("series_id"),
        "error": scrub(data.get("error")) if data.get("error") else None,
        "created_at": data.get("created_at"),
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
    }


def system_jobs_summary(
    db,
    *,
    series_scope: str | None = None,
    recent_limit: int = 5,
) -> dict[str, Any]:
    """Job queue counts plus recent render/failure slices (series scoped).

    Uses aggregate SQL (``GROUP BY status`` + two indexed-order ``LIMIT``
    queries) instead of loading every job row into Python.
    """

    empty = {
        "total": 0,
        "by_status": {},
        "active": 0,
        "recent_renders": [],
        "recent_failures": [],
    }
    if db is None:
        return empty
    limit = max(0, int(recent_limit))
    try:
        if not repository.table_exists(db, "job"):
            return empty
        where = "(? IS NULL OR series_id IN (SELECT value FROM json_each(?)))"
        params: tuple[Any, ...] = (series_scope, series_scope)
        count_rows = db.execute(
            f"SELECT COALESCE(status,'unknown') AS status, COUNT(*) AS n FROM job "
            f"WHERE {where} GROUP BY COALESCE(status,'unknown')",
            params,
        ).fetchall()
        by_status = {str(row["status"]): int(row["n"]) for row in count_rows}
        renders: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []
        if limit > 0:
            columns = (
                "id,series_id,type,target,priority,status,retry_count,error,"
                "created_at,started_at,finished_at"
            )
            order = "ORDER BY COALESCE(finished_at, started_at, created_at) DESC, id DESC"
            render_rows = db.execute(
                f"SELECT {columns} FROM job WHERE {where} "
                f"AND lower(COALESCE(type,'')) LIKE 'render%' {order} LIMIT ?",
                (*params, limit),
            ).fetchall()
            renders = [_job_view(row) for row in render_rows]
            placeholders = ",".join("?" for _ in _FAILED_JOB_STATES)
            failure_rows = db.execute(
                f"SELECT {columns} FROM job WHERE {where} "
                f"AND COALESCE(status,'') IN ({placeholders}) {order} LIMIT ?",
                (*params, *_FAILED_JOB_STATES, limit),
            ).fetchall()
            failures = [_job_view(row) for row in failure_rows]
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("failed to read job summary: %s", exc)
        return empty
    total = sum(by_status.values())
    active = sum(by_status.get(state, 0) for state in _ACTIVE_JOB_STATES)
    return {
        "total": total,
        "by_status": by_status,
        "active": active,
        "recent_renders": renders,
        "recent_failures": failures,
    }


def system_status(
    data_root: Path | str,
    *,
    state=None,
) -> dict[str, Any]:
    """Aggregate read-only system/ops snapshot (no DB access, no open connection).

    Disk/GPU/C: scan/backups collection can spawn ``nvidia-smi`` (up to two
    timeouts); callers add the DB-backed ``jobs`` section afterwards with
    :func:`system_jobs_summary` so no SQLite connection is held while probing.
    """

    root = Path(data_root).resolve()
    disk = disk_usage(root, state=state)
    gpu = gpu_metrics(state=state, data_root=root)
    gpu_hist = gpu_history(root, limit=5)
    cscan = c_scan_status(root)
    cscan_hist = c_scan_history(root, limit=5)
    backups = backups_status(root)
    cscan_view: dict[str, Any] = {
        "status": cscan.get("status"),
        "source": cscan.get("source"),
        "latest": cscan.get("latest"),
        "allowlist_count": len(cscan.get("allowlist") or []),
        "m0_final": cscan.get("m0_final"),
        "scan_executed": cscan.get("scan_executed"),
    }
    if cscan.get("error"):
        cscan_view["error"] = cscan["error"]
    backup_entries = backups.get("backups") or []
    return {
        "status": "ok",
        "read_only": True,
        "checked_at": now_iso(),
        "service": {"status": "ok"},
        "disk": disk,
        "gpu": gpu,
        "gpu_history": {
            "status": gpu_hist.get("status"),
            "window_hours": gpu_hist.get("window_hours"),
            "retention_hours": gpu_hist.get("retention_hours"),
            "max_samples": gpu_hist.get("max_samples"),
            "count": gpu_hist.get("count"),
            "total": gpu_hist.get("total"),
            "latest": gpu_hist.get("latest"),
            "summary": gpu_hist.get("summary"),
        },
        "c_scan": cscan_view,
        "c_scan_history": {
            "status": cscan_hist.get("status"),
            "count": cscan_hist.get("count"),
            "total": cscan_hist.get("total"),
            "alert_entries": cscan_hist.get("alert_entries"),
            "latest": cscan_hist.get("latest"),
            "latest_diff": cscan_hist.get("latest_diff"),
            "latest_alerts": cscan_hist.get("latest_alerts"),
            "thresholds": cscan_hist.get("thresholds"),
        },
        "backups": {
            "status": backups.get("status"),
            "count": backups.get("count"),
            "latest": backup_entries[0] if backup_entries else None,
            "names": [item.get("name") for item in backup_entries[:10]],
        },
        "jobs": {
            "total": 0,
            "by_status": {},
            "active": 0,
            "recent_renders": [],
            "recent_failures": [],
        },
    }


def _emit_c_scan_alert_event(state, entry: dict[str, Any]) -> None:
    """Best-effort ``ops.c_scan.alert`` event so SSE/webhook consumers can react."""

    db = getattr(state, "db", None) if state is not None else None
    if db is None:
        return
    alerts = [
        alert
        for alert in entry.get("alerts") or []
        if alert.get("severity") in ("warning", "error", "critical")
    ]
    if not alerts:
        return
    payload = {
        "run_id": entry.get("run_id"),
        "verdict": entry.get("verdict"),
        "findings_count": entry.get("findings_count"),
        "new_findings_count": (entry.get("diff") or {}).get("new_findings_count"),
        "alerts": [
            {
                "code": alert.get("code"),
                "severity": alert.get("severity"),
                "message": alert.get("message"),
            }
            for alert in alerts
        ],
    }
    with db.write() as conn:
        core_events.append(
            conn, "ops.c_scan.alert", str(entry.get("run_id") or ""), payload, None
        )


def _execute_ops_run(
    state,
    registry: dict[str, Any],
    root: Path,
    record: dict[str, Any],
    argv: list[str],
    timeout: float,
) -> None:
    started = time.monotonic()
    updates: dict[str, Any] = {}
    stdout = ""
    try:
        result = _invoke_ops_runner(state, argv, timeout, root)
        duration = getattr(result, "duration", None)
        if not isinstance(duration, (int, float)) or not duration >= 0:
            duration = time.monotonic() - started
        returncode = getattr(result, "returncode", None)
        timed_out = bool(getattr(result, "timed_out", False))
        stdout = getattr(result, "stdout", "") or ""
        stderr = getattr(result, "stderr", "") or ""
        status, outcome, error = _classify_ops_result(
            record["kind"], returncode, timed_out, stdout
        )
        updates = {
            "returncode": returncode,
            "timed_out": timed_out,
            "status": status,
            "outcome": outcome,
            "error": error,
            "stdout_tail": _scrub_output(stdout),
            "stderr_tail": _scrub_output(stderr),
        }
        if record["kind"] == "backup":
            receipt = _extract_backup_receipt(stdout)
            if receipt:
                updates["backup_receipt"] = receipt
        elif record["kind"] == "c_scan":
            parsed = parse_c_scan_output(stdout)
            updates["c_scan"] = {
                "verdict": parsed["verdict"],
                "findings_count": parsed["findings_count"],
                "dirs_scanned": parsed["dirs_scanned"],
                "files_scanned": parsed["files_scanned"],
                "errors": parsed["errors"],
                "elapsed_sec": parsed["elapsed_sec"],
                "baseline_updated": parsed["baseline_updated"],
            }
    except Exception as exc:
        duration = time.monotonic() - started
        updates = {
            "status": "failed",
            "outcome": "error",
            "error": f"{type(exc).__name__}: {exc}"[:MAX_OPS_ERROR_CHARS],
        }
    finally:
        final = dict(record)
        final.update(updates)
        final["finished_at"] = now_iso()
        final["duration_sec"] = round(float(duration), 3)
        if final.get("status") == "running":
            final["status"] = "failed"
            final["outcome"] = "error"
            final["error"] = final.get("error") or "interrupted"
        final["receipt_path"] = f"{OPS_RUNS_DIR}/{final['run_id']}.json"
        if record["kind"] == "c_scan":
            # Record history before marking the live run finished so a client
            # that polls until completion always sees the history entry.
            try:
                entry = record_c_scan_result(root, final, stdout)
                final["c_scan_history"] = {
                    "recorded": True,
                    "history_id": entry.get("id"),
                    "verdict": entry.get("verdict"),
                    "findings_count": entry.get("findings_count"),
                    "alert": bool(entry.get("alert")),
                    "alerts": [
                        alert.get("code") for alert in entry.get("alerts") or []
                    ],
                }
                if entry.get("alert"):
                    try:
                        _emit_c_scan_alert_event(state, entry)
                    except Exception as exc:  # pragma: no cover - defensive
                        logger.warning(
                            "failed to emit ops.c_scan.alert for %s: %s",
                            final["run_id"],
                            exc,
                        )
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning(
                    "failed to record c-scan history for %s: %s", final["run_id"], exc
                )
                final["c_scan_history"] = {
                    "recorded": False,
                    "error": f"{type(exc).__name__}: {exc}"[:MAX_OPS_ERROR_CHARS],
                }
        with registry["lock"]:
            record.update(final)
        try:
            _write_run_receipt(root, record)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("failed to write ops run receipt for %s: %s", record["run_id"], exc)
        finally:
            with registry["lock"]:
                if registry["active"].get(record["kind"]) == record["run_id"]:
                    del registry["active"][record["kind"]]


def _public_run(record: dict[str, Any]) -> dict[str, Any]:
    return scrub(copy.deepcopy(record))


def start_ops_run(
    state,
    data_root: Path | str,
    kind: str,
    params: dict[str, Any],
    *,
    actor: str,
) -> dict[str, Any]:
    if kind not in OPS_KINDS:
        raise Error("invalid_ops_kind", 422, kind=kind)
    root = Path(data_root).resolve()
    script = resolve_ops_script(kind, root)
    argv = _ops_argv(kind, script, root, params)
    timeout = _op_timeout(kind, state)
    registry = _ops_registry(state)
    run_id = (
        f"{kind.replace('_', '-')}-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-"
        f"{uuid4().hex[:6]}"
    )
    record: dict[str, Any] = {
        "run_id": run_id,
        "kind": kind,
        "action": (
            "backup_verify"
            if kind == "backup" and params.get("verify_only")
            else kind
        ),
        "status": "running",
        "outcome": None,
        "returncode": None,
        "timed_out": False,
        "started_at": now_iso(),
        "finished_at": None,
        "duration_sec": None,
        "params": dict(params),
        "actor": actor,
        "script": str(script),
        "argv": argv,
        "timeout_sec": timeout,
        "error": None,
        "stdout_tail": None,
        "stderr_tail": None,
        "receipt_path": f"{OPS_RUNS_DIR}/{run_id}.json",
    }
    with registry["lock"]:
        active = registry["active"].get(kind)
        if active:
            raise Error("ops_run_in_progress", 409, kind=kind, run_id=active)
        registry["active"][kind] = run_id
        registry["runs"][run_id] = record
        if len(registry["runs"]) > MAX_OPS_RUNS:
            active_ids = set(registry["active"].values())
            for stale_id in list(registry["runs"].keys()):
                if len(registry["runs"]) <= MAX_OPS_RUNS:
                    break
                if stale_id not in active_ids:
                    registry["runs"].pop(stale_id, None)
    try:
        # Persist the in-flight state before spawning the child so a restart
        # during the run cannot silently lose it (recovered as interrupted).
        with registry["lock"]:
            snapshot = _public_run(record)
        _write_run_receipt(root, snapshot)
    except Exception as exc:
        with registry["lock"]:
            registry["runs"].pop(run_id, None)
            if registry["active"].get(kind) == run_id:
                registry["active"].pop(kind, None)
        raise Error(
            "ops_receipt_failed",
            503,
            detail=f"{type(exc).__name__}: {exc}"[:MAX_OPS_ERROR_CHARS],
        ) from exc
    threading.Thread(
        target=_execute_ops_run,
        args=(state, registry, root, record, argv, timeout),
        name=f"ops-{run_id}",
        daemon=True,
    ).start()
    with registry["lock"]:
        return _public_run(record)


def start_c_scan_run(
    state,
    data_root: Path | str,
    *,
    actor: str,
    hours: int = 24,
    max_list: int = 100,
    update_baseline: bool = False,
) -> dict[str, Any]:
    return start_ops_run(
        state,
        data_root,
        "c_scan",
        {
            "hours": int(hours),
            "max_list": int(max_list),
            "update_baseline": bool(update_baseline),
        },
        actor=actor,
    )


def start_backup_run(
    state,
    data_root: Path | str,
    *,
    actor: str,
    force: bool = False,
    verify_only: bool = False,
) -> dict[str, Any]:
    return start_ops_run(
        state,
        data_root,
        "backup",
        {"force": bool(force), "verify_only": bool(verify_only)},
        actor=actor,
    )


def list_ops_runs(
    data_root: Path | str,
    state,
    *,
    kind: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    root = Path(data_root).resolve()
    limit = min(100, max(1, int(limit)))
    registry = _ops_registry(state)
    with registry["lock"]:
        live = {run_id: copy.deepcopy(record) for run_id, record in registry["runs"].items()}
    merged: dict[str, dict[str, Any]] = {}
    for receipt in _load_run_receipts(root, kind=kind):
        merged[receipt["run_id"]] = receipt
    for run_id, record in live.items():
        merged[run_id] = record
    items = [
        record
        for record in merged.values()
        if kind is None or record.get("kind") == kind
    ]
    items.sort(
        key=lambda item: (str(item.get("started_at") or ""), str(item.get("run_id") or "")),
        reverse=True,
    )
    items = items[:limit]
    return {
        "runs": [scrub(item) for item in items],
        "count": len(items),
        "checked_at": now_iso(),
    }


def get_ops_run(
    data_root: Path | str, state, run_id: str
) -> dict[str, Any]:
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise Error("ops_run_not_found", 404, run_id=run_id)
    registry = _ops_registry(state)
    with registry["lock"]:
        record = registry["runs"].get(run_id)
        if record is not None:
            return _public_run(record)
    root = Path(data_root).resolve()
    try:
        _, path = paths.resolve_inside(
            root, f"{OPS_RUNS_DIR}/{run_id}.json", field="ops-runs"
        )
    except Error as exc:
        raise Error("ops_run_not_found", 404, run_id=run_id) from exc
    if path.is_file():
        try:
            if path.stat().st_size <= MAX_OPS_RECEIPT_BYTES:
                doc = json.loads(path.read_text(encoding="utf8"))
                if isinstance(doc, dict) and doc.get("run_id") == run_id:
                    return scrub(doc)
        except (OSError, UnicodeDecodeError, ValueError):
            pass
    raise Error("ops_run_not_found", 404, run_id=run_id)
