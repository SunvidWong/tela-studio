"""Path sandboxing and safe file helpers for the library API.

Every path that a client can register (reference images, model registry paths,
consent attachment metadata) is confined to the configured ``data_root``:

* ``..`` components, UNC paths (``\\\\server\\share``) and foreign Windows drive
  letters are rejected;
* symlinks are resolved before the containment check, so a link inside
  ``data_root`` that points outside is rejected;
* ``secrets`` directories and local secret / database files are never accepted;
* uploaded bytes are written with content-addressed names below
  ``<data_root>/library/uploads`` using temp file + ``os.replace`` so existing
  files are never silently overwritten.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..core.errors import Error

_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")
_MAX_PATH_LEN = 1024
_UNSAFE_FILENAME_CHARS = re.compile(r"[^\w.\-]", re.UNICODE)
_HASH_CHUNK = 1024 * 1024

# Reference images (character/scene cards) may only point at dedicated library
# image locations or the owning series' project tree; arbitrary data_root files
# (consent scans, other series' media, secrets) are rejected.
REFERENCE_ALLOWED_PREFIXES = (
    "library/uploads/",
    "library/refs/",
    "library/characters/",
    "library/scenes/",
    "library/assets/",
)
REFERENCE_DENIED_PREFIXES = ("library/voices/",)


def _invalid(field: str, reason: str | None = None) -> Error:
    details: dict[str, Any] = {"field": field}
    if reason:
        details["reason"] = reason
    return Error("invalid_path", 422, **details)


def _is_unc(text: str) -> bool:
    return text.startswith(("\\\\", "//"))


def data_root_of(value: Any) -> Path:
    return Path(value).resolve()


def resolve_inside(
    data_root: Path | str,
    raw: Any,
    *,
    field: str = "path",
    allow_root: bool = False,
) -> tuple[str, Path]:
    """Resolve ``raw`` to a path inside ``data_root``.

    Returns ``(relative_posix_path, resolved_path)`` or raises
    ``Error("invalid_path", 422)``.
    """

    if not isinstance(raw, str):
        raise _invalid(field, "must_be_string")
    text = raw.strip()
    if not text or "\x00" in text:
        raise _invalid(field, "empty_or_nul")
    if len(text) > _MAX_PATH_LEN:
        raise _invalid(field, "too_long")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise _invalid(field, "control_characters")

    normalized = text.replace("\\", "/")
    if _is_unc(normalized):
        raise _invalid(field, "unc_path_not_allowed")
    if any(part == ".." for part in normalized.split("/")):
        raise _invalid(field, "parent_traversal")
    # A Windows drive-qualified path is only acceptable on Windows where it can
    # genuinely resolve inside the configured data root.
    if _WINDOWS_DRIVE.match(normalized) and os.name != "nt":
        raise _invalid(field, "foreign_drive_path")

    root = data_root_of(data_root)
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError) as exc:  # pragma: no cover - defensive
        raise _invalid(field, "unresolvable") from exc
    if not resolved.is_relative_to(root):
        raise _invalid(field, "outside_data_root")
    if resolved == root and not allow_root:
        raise _invalid(field, "data_root_itself")
    relative = resolved.relative_to(root).as_posix()
    parts = [part.lower() for part in Path(relative).parts]
    if any(part == "secrets" for part in parts):
        raise _invalid(field, "secrets_directory")
    if any(
        part.startswith(".env") or part.startswith("studio.db") for part in parts
    ):
        raise _invalid(field, "protected_file")
    return relative, resolved


def safe_optional_relative(
    data_root: Path | str, raw: Any, *, field: str = "path"
) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str) and not raw.strip():
        return None
    relative, _ = resolve_inside(data_root, raw, field=field)
    return relative


def reference_path_violation(relative: str, series_id: str | None) -> str | None:
    """Return a stable reason when a reference-image path is not allowed."""

    path = str(relative or "").replace("\\", "/").lstrip("/")
    if not path:
        return "empty_path"
    if any(
        path == prefix.rstrip("/") or path.startswith(prefix)
        for prefix in REFERENCE_DENIED_PREFIXES
    ):
        return "forbidden_location"
    if any(path.startswith(prefix) for prefix in REFERENCE_ALLOWED_PREFIXES):
        return None
    if path.startswith("projects/"):
        parts = path.split("/")
        if len(parts) >= 3 and series_id and parts[1] == str(series_id):
            return None
        return "series_mismatch_or_unscoped"
    return "path_not_allowed"


def validate_reference_inside(
    data_root: Path | str,
    raw: Any,
    *,
    field: str = "reference_images",
    series_id: str | None = None,
) -> tuple[str, Path]:
    """Resolve a reference path inside ``data_root`` and enforce the image policy."""

    relative, resolved = resolve_inside(data_root, raw, field=field)
    violation = reference_path_violation(relative, series_id)
    if violation:
        raise Error(
            "invalid_path",
            422,
            field=field,
            path=relative,
            reason=f"reference image path is not allowed ({violation})",
        )
    return relative, resolved


def existing_file(
    data_root: Path | str, raw: Any, *, field: str = "path"
) -> Path | None:
    """Return the resolved file inside ``data_root`` or ``None``."""

    try:
        _, resolved = resolve_inside(data_root, raw, field=field)
    except Error:
        return None
    if resolved.is_file():
        return resolved
    return None


def sanitize_filename(raw: Any, *, field: str = "filename") -> str:
    """Return a single safe path component for an uploaded file."""

    if not isinstance(raw, str):
        raise Error("invalid_filename", 422, fields=[field])
    text = raw.strip()
    if not text:
        raise Error("invalid_filename", 422, fields=[field])
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise Error("invalid_filename", 422, fields=[field])
    if "/" in text or "\\" in text or ".." in text:
        raise Error("invalid_filename", 422, fields=[field])
    cleaned = _UNSAFE_FILENAME_CHARS.sub("_", text).strip(". ")
    if not cleaned or cleaned in {".", ".."}:
        raise Error("invalid_filename", 422, fields=[field])
    if len(cleaned) > 120:
        stem, dot, suffix = cleaned.rpartition(".")
        if dot and stem and len(suffix) <= 16:
            cleaned = stem[: 120 - len(suffix) - 1] + "." + suffix
        else:
            cleaned = cleaned[:120]
    return cleaned


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_inside(
    data_root: Path | str,
    relative: str,
    data: bytes,
    *,
    field: str = "path",
) -> Path:
    """Write ``data`` to ``data_root/relative`` without overwriting other bytes.

    If the target already exists its bytes must match ``data`` (content
    addressed reuse); otherwise a conflict is raised and nothing is touched.
    """

    _, target = resolve_inside(data_root, relative, field=field)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Re-validate after directory creation in case a symlink appeared.
    _, target = resolve_inside(data_root, relative, field=field)
    if target.exists():
        if not target.is_file():
            raise Error("upload_conflict", 409, field=field)
        if sha256_file(target) == sha256_bytes(data):
            return target
        raise Error("upload_conflict", 409, field=field)
    tmp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:  # pragma: no cover - defensive
                pass
    return target
