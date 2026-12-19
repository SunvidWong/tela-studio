"""Filesystem helpers for Delivery outputs (always confined to data_root)."""

from __future__ import annotations

import hashlib
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from ..core.errors import Error

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def safe_segment(value: object, fallback: str = "x") -> str:
    text = str(value) if value is not None else ""
    cleaned = _SAFE.sub("_", text).strip("._-")
    return cleaned[:120] or fallback


def episode_dir(data_root, series_id: str, episode_id: str) -> Path:
    root = Path(data_root).resolve()
    path = (
        root
        / "projects"
        / safe_segment(series_id, "series")
        / "episodes"
        / safe_segment(episode_id, "episode")
    ).resolve()
    ensure_within(root, path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def output_root(data_root, series_id: str, episode_id: str) -> Path:
    path = (episode_dir(data_root, series_id, episode_id) / "out").resolve()
    ensure_within(Path(data_root).resolve(), path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_within(root: Path | str, path: Path | str) -> Path:
    resolved_root = Path(root).resolve()
    resolved_path = Path(path).resolve()
    if not resolved_path.is_relative_to(resolved_root):
        raise Error("invalid_path", 422, path=str(path))
    return resolved_path


def prepare_file_path(data_root, series_id: str, episode_id: str, *parts: str) -> Path:
    """Return a validated absolute path under the episode output directory."""

    base = output_root(data_root, series_id, episode_id)
    candidate = base.joinpath(*[safe_segment(part, "file") if i < len(parts) - 1 else part for i, part in enumerate(parts)])
    resolved = candidate.resolve()
    ensure_within(Path(data_root).resolve(), resolved)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def atomic_write_text(path: Path | str, text: str) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    # newline="\n" keeps artifact bytes (and checksums) identical on Windows.
    tmp.write_text(text, encoding="utf8", newline="\n")
    os.replace(tmp, target)
    return target


def atomic_write_bytes(path: Path | str, payload: bytes) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    tmp.write_bytes(payload)
    os.replace(tmp, target)
    return target


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def sha256_file(path: Path | str) -> str | None:
    target = Path(path)
    if not target.is_file():
        return None
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 128), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_info(path: Path | str) -> dict:
    target = Path(path)
    exists = target.is_file()
    return {
        "path": str(target),
        "exists": exists,
        "size_bytes": target.stat().st_size if exists else None,
        "sha256": sha256_file(target) if exists else None,
    }


def relative_name(root: Path | str, path: Path | str) -> str:
    try:
        # POSIX separators keep checksum keys stable across Windows and POSIX.
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return str(path)
