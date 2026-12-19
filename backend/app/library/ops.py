"""Read-only Operations endpoints (disk, C: scan baseline, backups, GPU leases).

Nothing in this module executes a scan, deletes files, calls external
processes or exposes secret material (lease tokens are reported only as a
presence flag).
"""

from __future__ import annotations

import json
import os
import shutil
import time
from datetime import datetime, timezone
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


def _iso_from_epoch(value: float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")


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
