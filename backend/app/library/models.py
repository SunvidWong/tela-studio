"""Domain constants and small helpers for the library / assets API.

The library module owns four tables (plan v4.7 module 2, sections 6/8/22):

* ``library_character`` / ``library_scene`` – role and scene cards with
  reference-image metadata, prompt tokens, tags and optimistic ``version``;
* ``library_model`` – checkpoint / LoRA registry metadata (path confined to
  ``data_root``, honest ``availability`` flag, license status);
* ``library_asset`` – uploaded / registered files stored content-addressed
  under ``<data_root>/library/uploads`` with ``license_status`` metadata.

The core migration (``app/core/migrations/0001_initial.sql``) is never
modified; :mod:`app.library.migrations` adds these tables idempotently.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

UPLOAD_DIR = "library/uploads"

# Upload size limit (bytes) when neither app.state nor env overrides it.
DEFAULT_UPLOAD_MAX_BYTES = 25 * 1024 * 1024
UPLOAD_LIMIT_ENV = "TELA_LIBRARY_UPLOAD_MAX_BYTES"
# Only files up to this size are hashed automatically at registration time.
DEFAULT_MODEL_HASH_MAX_BYTES = 32 * 1024 * 1024
MODEL_HASH_LIMIT_ENV = "TELA_LIBRARY_MODEL_HASH_MAX_BYTES"
# Disk-space warning threshold (bytes) for GET /system/disk.
DEFAULT_DISK_MIN_FREE_BYTES = 5 * 1024 * 1024 * 1024
DISK_MIN_FREE_ENV = "TELA_DISK_MIN_FREE_BYTES"

SECRET_KEY_MARKERS = (
    "secret",
    "password",
    "passwd",
    "credential",
    "authorization",
    "private_key",
    "api_key",
    "apikey",
    "key_hash",
    "access_token",
    "refresh_token",
)


class RecordStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class ModelKind(StrEnum):
    CHECKPOINT = "checkpoint"
    LORA = "lora"


class LicenseStatus(StrEnum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    RESTRICTED = "restricted"
    REJECTED = "rejected"


LICENSE_STATUSES = tuple(item.value for item in LicenseStatus)
ASSET_KINDS = ("image", "audio", "video", "text", "other")

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".opus"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm", ".mkv", ".avi"}
TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".json",
    ".srt",
    ".ass",
    ".vtt",
    ".csv",
    ".edl",
    ".fcpxml",
    ".xml",
    ".yaml",
    ".yml",
}

MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".json": "application/json",
    ".srt": "text/plain; charset=utf-8",
    ".ass": "text/plain; charset=utf-8",
    ".vtt": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".edl": "text/plain; charset=utf-8",
    ".fcpxml": "application/xml; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
}

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_json(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    if not isinstance(value, str):
        return default
    text = value.strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    if lowered.endswith(("_id", "_ids", "_prefix", "_present", "_count", "_at", "_url")):
        return False
    return any(marker in lowered for marker in SECRET_KEY_MARKERS)


def scrub(value: Any, *, depth: int = 0) -> Any:
    """Recursively mask values stored under secret-looking keys."""

    if depth > 8:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            text_key = str(key)
            if _sensitive_key(text_key):
                result[text_key] = "[REDACTED]"
            else:
                result[text_key] = scrub(item, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [scrub(item, depth=depth + 1) for item in value]
    if isinstance(value, str):
        return value if len(value) <= 4000 else value[:3997] + "..."
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return scrub(str(value), depth=depth + 1)


def json_size(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, sort_keys=True))
    except (TypeError, ValueError):
        return -1


def derive_asset_kind(filename: str, content_type: str | None) -> str:
    media = (content_type or "").split(";", 1)[0].strip().lower()
    if media.startswith("image/"):
        return "image"
    if media.startswith("audio/"):
        return "audio"
    if media.startswith("video/"):
        return "video"
    if media.startswith("text/") or media in {
        "application/json",
        "application/xml",
        "application/x-yaml",
        "application/x-subrip",
    }:
        return "text"
    suffix = ("." + filename.rsplit(".", 1)[1].lower()) if "." in filename else ""
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    if suffix in AUDIO_EXTENSIONS:
        return "audio"
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    if suffix in TEXT_EXTENSIONS:
        return "text"
    return "other"


def default_content_type(filename: str) -> str:
    suffix = ("." + filename.rsplit(".", 1)[1].lower()) if "." in filename else ""
    return MEDIA_TYPES.get(suffix, "application/octet-stream")
