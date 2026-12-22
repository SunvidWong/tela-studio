"""Character-card similarity scoring for the Library API.

The endpoint compares one character card against other character cards in the
library and returns a similar-looking pair score plus a threshold-based
suggestion.  Two external backends can be configured (both optional):

* ``TELA_CHARACTER_SIMILARITY_CMD`` – an argv command (string template or JSON
  string array) implementing ``tela.character_similarity.request/1``.  Useful
  for a local CLIP embedding worker or an Ollama ``qwen3-vl:8b`` vision scorer.
  Supported placeholders: ``{request_json}`` and ``{out_path}`` (if neither is
  present the request JSON is written to stdin and the response JSON is read
  from stdout).
* ``TELA_CHARACTER_SIMILARITY_URL`` – an HTTP ``POST`` endpoint accepting the
  same request JSON and returning ``{"scores": [...]}`` (loopback by default;
  remote URLs require https or ``TELA_CHARACTER_SIMILARITY_ALLOW_REMOTE=1``).

When neither is configured the module computes an honest, deterministic
baseline locally: a hashed bag-of-words text vector cosine plus a perceptual
image similarity (exact sha256 match or a 16×16 grayscale ffmpeg decode when
ffmpeg is available).  The local backend is labelled ``local_feature_hash``
and never claims to be a learned semantic embedding.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import logging
import math
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..core.auth import Principal
from ..core.errors import Error
from . import paths, repository
from .models import MEDIA_TYPES, load_json, now_iso

logger = logging.getLogger(__name__)

SCHEMA_REQUEST = "tela.character_similarity.request/1"

DEFAULT_DUPLICATE_THRESHOLD = 0.80
DEFAULT_RELATED_MARGIN = 0.15
DEFAULT_MAX_CANDIDATES = 50
DEFAULT_TIMEOUT_SEC = 60.0
DEFAULT_MAX_IMAGE_BYTES = 2 * 1024 * 1024
TEXT_EMBEDDING_DIM = 256

_CMD_ENV = "TELA_CHARACTER_SIMILARITY_CMD"
_URL_ENV = "TELA_CHARACTER_SIMILARITY_URL"
_TIMEOUT_ENV = "TELA_CHARACTER_SIMILARITY_TIMEOUT"
_THRESHOLD_ENV = "TELA_CHARACTER_SIMILARITY_THRESHOLD"
_RELATED_MARGIN_ENV = "TELA_CHARACTER_SIMILARITY_RELATED_MARGIN"
_MAX_CANDIDATES_ENV = "TELA_CHARACTER_SIMILARITY_MAX_CANDIDATES"
_ALLOW_REMOTE_ENV = "TELA_CHARACTER_SIMILARITY_ALLOW_REMOTE"
_MAX_IMAGE_BYTES_ENV = "TELA_CHARACTER_SIMILARITY_MAX_IMAGE_BYTES"
_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")

PHOTO_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})


# ---------------------------------------------------------------------------
# configuration helpers
# ---------------------------------------------------------------------------


def _env_float(name: str, default: float, *, minimum: float, maximum: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        return default
    if not math.isfinite(value) or value < minimum or value > maximum:
        return default
    return value


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    if value < minimum or value > maximum:
        return default
    return value


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def similarity_thresholds(override: float | None = None) -> dict[str, float]:
    duplicate = (
        float(override)
        if override is not None
        else _env_float(
            _THRESHOLD_ENV,
            DEFAULT_DUPLICATE_THRESHOLD,
            minimum=0.0,
            maximum=1.0,
        )
    )
    margin = _env_float(
        _RELATED_MARGIN_ENV,
        DEFAULT_RELATED_MARGIN,
        minimum=0.0,
        maximum=1.0,
    )
    duplicate = max(0.0, min(1.0, duplicate))
    related = max(0.0, min(duplicate, duplicate - margin))
    return {"duplicate": round(duplicate, 4), "related": round(related, 4)}


def _timeout_seconds() -> float:
    return _env_float(
        _TIMEOUT_ENV,
        DEFAULT_TIMEOUT_SEC,
        minimum=0.1,
        maximum=600.0,
    )


def _max_candidates() -> int:
    return _env_int(
        _MAX_CANDIDATES_ENV,
        DEFAULT_MAX_CANDIDATES,
        minimum=1,
        maximum=200,
    )


def _max_image_bytes() -> int:
    return _env_int(
        _MAX_IMAGE_BYTES_ENV,
        DEFAULT_MAX_IMAGE_BYTES,
        minimum=1024,
        maximum=16 * 1024 * 1024,
    )


def _suggestion_for(
    score: float, thresholds: dict[str, float], *, advisory: bool = False
) -> str:
    if score >= thresholds["duplicate"]:
        return (
            "advisory_same_character_suspected"
            if advisory
            else "same_character_suspected"
        )
    if score >= thresholds["related"]:
        return "advisory_related_or_variant" if advisory else "related_or_variant"
    return "distinct"


# ---------------------------------------------------------------------------
# character payload building
# ---------------------------------------------------------------------------


def _character_list(row, column: str) -> list[Any]:
    value = load_json(row[column], [])
    return value if isinstance(value, list) else []


def _character_text(row) -> str:
    parts: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())

    add(row["name"])
    add(row["role"])
    add(row["description"])
    add(row["appearance"])
    for token in _character_list(row, "prompt_tokens_json"):
        add(token)
    for tag in _character_list(row, "tags_json"):
        add(tag)
    return " ".join(parts)


def _reference_images(
    data_root: Path, row, *, inline: bool, max_bytes: int
) -> tuple[list[dict[str, Any]], list[str], str | None]:
    """Resolve reference image metadata for external/local backends.

    Returns ``(images, missing_paths, inline_note)``.  Images are always
    confined to ``data_root`` and only PNG/JPEG/WebP files are considered.
    """

    images: list[dict[str, Any]] = []
    missing: list[str] = []
    inline_note: str | None = None
    for item in _character_list(row, "reference_images_json"):
        raw = item.get("path") if isinstance(item, dict) else item
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            relative, resolved = paths.resolve_inside(data_root, raw, field="reference_images")
        except Error:
            missing.append(str(raw))
            continue
        try:
            series_id = row["series_id"]
        except (KeyError, IndexError, TypeError):
            series_id = None
        if paths.reference_path_violation(relative, series_id):
            missing.append(relative)
            continue
        if not resolved.is_file():
            missing.append(relative)
            continue
        suffix = resolved.suffix.lower()
        if suffix not in PHOTO_EXTENSIONS:
            continue
        stat = resolved.stat()
        data = resolved.read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()
        entry: dict[str, Any] = {
            "path": relative,
            "resolved_path": str(resolved),
            "sha256": sha256,
            "size_bytes": stat.st_size,
            "content_type": MEDIA_TYPES.get(suffix, "application/octet-stream"),
            "exists": True,
        }
        if item.get("caption"):
            entry["caption"] = str(item["caption"])
        if inline:
            if stat.st_size <= max_bytes:
                entry["data_uri"] = (
                    f"data:{entry['content_type']};base64,"
                    + base64.b64encode(data).decode("ascii")
                )
            else:
                inline_note = "reference image exceeds inline byte limit; data_uri omitted"
        images.append(entry)
    return images, missing, inline_note


def _character_document(
    data_root: Path,
    row,
    *,
    inline_images: bool,
    max_image_bytes: int,
) -> dict[str, Any]:
    images, missing, inline_note = _reference_images(
        data_root, row, inline=inline_images, max_bytes=max_image_bytes
    )
    doc: dict[str, Any] = {
        "id": row["id"],
        "name": row["name"],
        "role": row["role"],
        "description": row["description"],
        "appearance": row["appearance"],
        "prompt_tokens": _character_list(row, "prompt_tokens_json"),
        "tags": _character_list(row, "tags_json"),
        "notes": row["notes"],
        "status": row["status"],
        "series_id": row["series_id"],
        "text": _character_text(row),
        "reference_images": images,
        "missing_reference_images": missing,
    }
    if inline_note:
        doc["inline_note"] = inline_note
    return doc


# ---------------------------------------------------------------------------
# local deterministic fallback
# ---------------------------------------------------------------------------


def _tokens(text: str) -> list[str]:
    lowered = text.lower()
    words = re.findall(r"[a-z0-9_]+", lowered)
    cjk = re.findall(r"[\u3400-\u9fff]", lowered)
    tokens = list(words)
    # Add character bigrams for CJK text and 3-grams for short ASCII tokens so
    # the local fallback still recognises near-identical spellings.
    for index in range(len(cjk) - 1):
        tokens.append(cjk[index] + cjk[index + 1])
    tokens.extend(cjk)
    for word in words:
        if len(word) >= 4:
            tokens.extend(word[i : i + 3] for i in range(len(word) - 2))
    return tokens


def _text_embedding(text: str) -> dict[int, float]:
    counts: dict[int, float] = {}
    for token in _tokens(text):
        bucket = int.from_bytes(
            hashlib.sha256(token.encode("utf8")).digest()[:4], "big"
        ) % TEXT_EMBEDDING_DIM
        counts[bucket] = counts.get(bucket, 0.0) + 1.0
    norm = math.sqrt(sum(value * value for value in counts.values()))
    if norm <= 0:
        return {}
    return {key: value / norm for key, value in counts.items()}


def _cosine_sparse(left: dict[int, float], right: dict[int, float]) -> float:
    if not left or not right:
        return 0.0
    if len(left) > len(right):
        left, right = right, left
    dot = sum(value * right.get(key, 0.0) for key, value in left.items())
    return max(0.0, min(1.0, dot))


def _image_gray(path: Path) -> list[float] | None:
    executable = os.getenv("TELA_FFMPEG") or shutil.which("ffmpeg")
    if not executable:
        return None
    try:
        proc = subprocess.run(
            [
                executable,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-vf",
                "scale=16:16:flags=area,format=gray",
                "-f",
                "rawvideo",
                "-",
            ],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or len(proc.stdout) < 256:
        return None
    return [float(byte) for byte in proc.stdout[:256]]


def _vector_cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    mean_left = sum(left) / len(left)
    mean_right = sum(right) / len(right)
    a = [value - mean_left for value in left]
    b = [value - mean_right for value in right]
    norm_a = math.sqrt(sum(value * value for value in a))
    norm_b = math.sqrt(sum(value * value for value in b))
    if norm_a <= 0 or norm_b <= 0:
        return 0.0
    cosine = sum(x * y for x, y in zip(a, b, strict=True)) / (norm_a * norm_b)
    return max(0.0, min(1.0, cosine))


def _image_similarity(
    target_images: list[dict[str, Any]],
    candidate_images: list[dict[str, Any]],
) -> tuple[float | None, dict[str, Any]]:
    if not target_images or not candidate_images:
        return None, {"method": "none", "reason": "no_reference_images"}
    target_hashes = {item["sha256"] for item in target_images}
    candidate_hashes = {item["sha256"] for item in candidate_images}
    if target_hashes & candidate_hashes:
        return 1.0, {"method": "sha256_exact", "matched": True}
    pairs: list[float] = []
    gray_cache: dict[str, list[float] | None] = {}
    for left in target_images[:2]:
        left_path = Path(str(left.get("resolved_path") or ""))
        if not left_path.is_file():
            continue
        if left["sha256"] not in gray_cache:
            gray_cache[left["sha256"]] = _image_gray(left_path)
        left_gray = gray_cache[left["sha256"]]
        if not left_gray:
            continue
        for right in candidate_images[:2]:
            right_path = Path(str(right.get("resolved_path") or ""))
            if not right_path.is_file():
                continue
            if right["sha256"] not in gray_cache:
                gray_cache[right["sha256"]] = _image_gray(right_path)
            right_gray = gray_cache[right["sha256"]]
            if not right_gray:
                continue
            pairs.append(_vector_cosine(left_gray, right_gray))
    if pairs:
        return max(pairs), {"method": "ffmpeg_gray16_cosine", "samples": len(pairs)}
    return 0.0, {"method": "sha256_only", "matched": False}


def _local_score(
    target_doc: dict[str, Any],
    candidate_doc: dict[str, Any],
    *,
    mode: str,
) -> tuple[float, dict[str, Any]]:
    text_score = _cosine_sparse(
        _text_embedding(target_doc["text"]),
        _text_embedding(candidate_doc["text"]),
    )
    image_score, image_details = _image_similarity(
        target_doc["reference_images"], candidate_doc["reference_images"]
    )
    components: dict[str, Any] = {
        "text": round(text_score, 4),
        "image": round(image_score, 4) if image_score is not None else None,
        "image_method": image_details,
    }
    if mode == "text":
        return text_score, components
    if mode == "image":
        if image_score is None:
            return 0.0, components
        return image_score, components
    # auto / hybrid
    if image_score is None:
        return text_score, components
    score = 0.4 * text_score + 0.6 * image_score
    return score, components


# ---------------------------------------------------------------------------
# external backends
# ---------------------------------------------------------------------------


def _tokenize_command(raw: str) -> list[str]:
    text = raw.strip()
    if not text:
        raise Error("similarity_not_configured", 503, reason="empty_command")
    if len(text) > 16384:
        raise Error("similarity_not_configured", 503, reason="command_too_long")
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise Error(
                "similarity_not_configured", 503, reason="invalid_command_json"
            ) from exc
        if (
            not isinstance(parsed, list)
            or not parsed
            or not all(isinstance(item, str) for item in parsed)
        ):
            raise Error(
                "similarity_not_configured", 503, reason="invalid_command_json"
            )
        argv = list(parsed)
    else:
        if os.name == "nt":
            parts = shlex.split(text, posix=False)
            argv = [
                part[1:-1]
                if len(part) >= 2 and part[0] == part[-1] and part[0] in ("'", '"')
                else part
                for part in parts
            ]
        else:
            try:
                argv = shlex.split(text)
            except ValueError as exc:
                raise Error(
                    "similarity_not_configured", 503, reason="invalid_command"
                ) from exc
        if not argv:
            raise Error("similarity_not_configured", 503, reason="empty_command")
    if any("\x00" in item for item in argv):
        raise Error("similarity_not_configured", 503, reason="invalid_command")
    return argv


def _substitute(tokens: list[str], substitutions: dict[str, str]) -> list[str]:
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in substitutions:
            raise Error(
                "similarity_not_configured",
                503,
                reason="unknown_command_placeholder",
                placeholder=key,
            )
        return substitutions[key]

    return [_PLACEHOLDER_RE.sub(replace, token) for token in tokens]


def _parse_external_scores(
    payload: Any, candidate_ids: list[str]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Validate an external similarity response; fail closed on bad output."""

    if not isinstance(payload, dict):
        raise Error("similarity_invalid_output", 502, reason="response_not_object")
    raw_scores = payload.get("scores")
    if raw_scores is None:
        for alias in ("results", "pairs"):
            if alias in payload:
                raw_scores = payload.get(alias)
                break
    meta: dict[str, Any] = {}
    for key in ("provider", "model", "model_version", "backend", "note"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            meta[key] = value.strip()[:200]
    if isinstance(payload.get("semantic"), bool):
        meta["semantic"] = payload["semantic"]
    scores: dict[str, dict[str, Any]] = {}
    if isinstance(raw_scores, dict):
        iterable = []
        for key, value in raw_scores.items():
            if isinstance(value, dict):
                entry = {"candidate_id": key, **value}
                entry.setdefault("score", value.get("score"))
                iterable.append(entry)
            else:
                iterable.append({"candidate_id": key, "score": value})
    elif isinstance(raw_scores, list):
        iterable = raw_scores
    else:
        raise Error("similarity_invalid_output", 502, reason="missing_scores")
    for index, item in enumerate(iterable):
        if not isinstance(item, dict):
            raise Error(
                "similarity_invalid_output",
                502,
                reason="score_entry_not_object",
                index=index,
            )
        candidate_id = (
            item.get("candidate_id")
            or item.get("candidate")
            or item.get("id")
        )
        if not isinstance(candidate_id, str) or not candidate_id:
            raise Error(
                "similarity_invalid_output",
                502,
                reason="missing_candidate_id",
                index=index,
            )
        if candidate_id in scores:
            raise Error(
                "similarity_invalid_output",
                502,
                reason="duplicate_candidate_id",
                candidate_id=candidate_id,
            )
        value = item.get("score")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise Error(
                "similarity_invalid_output",
                502,
                reason="score_not_number",
                candidate_id=candidate_id,
            )
        score = float(value)
        if not math.isfinite(score) or score < 0.0 or score > 1.0:
            raise Error(
                "similarity_invalid_output",
                502,
                reason="score_out_of_range",
                candidate_id=candidate_id,
            )
        entry: dict[str, Any] = {"score": score}
        if isinstance(item.get("details"), dict):
            entry["details"] = item["details"]
        if isinstance(item.get("components"), dict):
            entry["components"] = item["components"]
        scores[candidate_id] = entry
    expected = set(candidate_ids)
    actual = set(scores)
    if actual != expected:
        raise Error(
            "similarity_invalid_output",
            502,
            reason="candidate_ids_mismatch",
            missing=sorted(expected - actual)[:10],
            unexpected=sorted(actual - expected)[:10],
        )
    return [
        {"candidate_id": candidate_id, **scores[candidate_id]}
        for candidate_id in candidate_ids
    ], meta


def _run_command_backend(
    command_raw: str, request_doc: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    tokens = _tokenize_command(command_raw)
    timeout = _timeout_seconds()
    candidate_ids = [item["id"] for item in request_doc["candidates"]]
    try:
        with tempfile.TemporaryDirectory(prefix="tela-char-sim-") as tmp:
            tmp_path = Path(tmp)
            request_path = tmp_path / "request.json"
            out_path = tmp_path / "response.json"
            request_path.write_text(
                json.dumps(request_doc, ensure_ascii=False, sort_keys=True),
                encoding="utf8",
            )
            has_placeholder = any(
                "{request_json}" in token or "{out_path}" in token
                for token in tokens
            )
            argv = _substitute(
                tokens,
                {
                    "request_json": str(request_path),
                    "out_path": str(out_path),
                    "data_root": str(request_doc.get("data_root") or ""),
                },
            )
            stdin_data = None
            if not has_placeholder:
                stdin_data = request_path.read_bytes()
            try:
                proc = subprocess.run(
                    argv,
                    input=stdin_data,
                    capture_output=True,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise Error(
                    "similarity_timeout", 504, timeout_seconds=timeout
                ) from exc
            except OSError as exc:
                raise Error(
                    "similarity_failed",
                    502,
                    reason=f"command_start_failed: {type(exc).__name__}",
                ) from exc
            if proc.returncode != 0:
                stderr_tail = proc.stderr.decode("utf8", "replace")[-500:]
                logger.warning(
                    "character similarity command failed rc=%s stderr=%s",
                    proc.returncode,
                    stderr_tail,
                )
                raise Error(
                    "similarity_failed",
                    502,
                    reason="command_failed",
                    returncode=proc.returncode,
                )
            payload: Any = None
            if out_path.is_file():
                try:
                    payload = json.loads(out_path.read_text(encoding="utf8"))
                except (OSError, ValueError) as exc:
                    raise Error(
                        "similarity_invalid_output",
                        502,
                        reason="output_file_invalid_json",
                    ) from exc
            elif proc.stdout.strip():
                try:
                    payload = json.loads(proc.stdout.decode("utf8", "replace"))
                except ValueError as exc:
                    raise Error(
                        "similarity_invalid_output",
                        502,
                        reason="stdout_invalid_json",
                    ) from exc
            else:
                raise Error(
                    "similarity_invalid_output",
                    502,
                    reason="no_output",
                )
            scores, meta = _parse_external_scores(payload, candidate_ids)
            meta.setdefault("provider", "command")
            meta.setdefault(
                "model",
                Path(argv[0]).name if argv else "command",
            )
            return scores, meta
    except Error:
        raise


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_http_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise Error("similarity_not_configured", 503, reason="invalid_url")
    loopback = _is_loopback_host(parsed.hostname)
    if not loopback:
        allow_remote = _env_flag(_ALLOW_REMOTE_ENV, False)
        if parsed.scheme == "http" and not allow_remote:
            raise Error(
                "similarity_egress_blocked",
                403,
                reason="remote_http_requires_allow_remote",
                hint=f"use https, loopback, or set {_ALLOW_REMOTE_ENV}=1",
            )
        if parsed.scheme == "https" and not allow_remote:
            # Remote data egress with character reference images stays opt-in.
            raise Error(
                "similarity_egress_blocked",
                403,
                reason="remote_requires_allow_remote",
                hint=f"set {_ALLOW_REMOTE_ENV}=1 to allow remote similarity calls",
            )
    return url


def _post_json(url: str, request_doc: dict[str, Any], timeout: float) -> Any:
    import httpx

    try:
        response = httpx.post(url, json=request_doc, timeout=timeout)
    except httpx.TimeoutException as exc:
        raise Error(
            "similarity_timeout", 504, timeout_seconds=timeout
        ) from exc
    except httpx.HTTPError as exc:
        raise Error(
            "similarity_failed", 502, reason=type(exc).__name__
        ) from exc
    if response.status_code < 200 or response.status_code >= 300:
        raise Error(
            "similarity_failed",
            502,
            reason="http_status",
            status_code=response.status_code,
        )
    try:
        return response.json()
    except ValueError as exc:
        raise Error(
            "similarity_invalid_output", 502, reason="http_invalid_json"
        ) from exc


def _run_http_backend(
    url: str, request_doc: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    validated = _validate_http_url(url)
    payload = _post_json(validated, request_doc, _timeout_seconds())
    candidate_ids = [item["id"] for item in request_doc["candidates"]]
    scores, meta = _parse_external_scores(payload, candidate_ids)
    meta.setdefault("provider", "http")
    meta.setdefault("model", "http")
    return scores, meta


# ---------------------------------------------------------------------------
# service entry point
# ---------------------------------------------------------------------------


def _select_candidates(db, user: Principal, target_id: str, candidate_ids):
    if candidate_ids is not None:
        unique: list[str] = []
        for candidate_id in candidate_ids:
            if candidate_id == target_id:
                raise Error(
                    "invalid_input",
                    422,
                    fields=["candidate_ids"],
                    reason="candidate_ids must not include the target character",
                )
            if candidate_id in unique:
                raise Error(
                    "invalid_input",
                    422,
                    fields=["candidate_ids"],
                    reason="duplicate candidate_id",
                )
            unique.append(candidate_id)
        if not unique:
            return [], False
        rows = []
        for candidate_id in unique:
            row = repository.fetch_row(db, "library_character", candidate_id)
            if row is None:
                raise Error(
                    "not_found", 404, resource="character", id=candidate_id
                )
            if not repository.principal_allows(user, row["series_id"]):
                raise Error("forbidden", 403)
            rows.append(row)
        return rows, False
    rows = db.execute(
        "SELECT * FROM library_character WHERE deleted_at IS NULL "
        "ORDER BY created_at DESC, id"
    ).fetchall()
    eligible = [
        row
        for row in rows
        if row["id"] != target_id and repository.principal_allows(user, row["series_id"])
    ]
    limit = _max_candidates()
    return eligible[:limit], len(eligible) > limit


def prepare_similarity(
    db,
    data_root: Path | str,
    user: Principal,
    character_id: str,
    *,
    candidate_ids: list[str] | None = None,
    threshold: float | None = None,
    mode: str = "auto",
    include_details: bool = True,
) -> dict[str, Any]:
    """Load characters/docs while the DB connection is open (no external I/O)."""

    data_root_path = Path(data_root).resolve()
    target_row = repository.fetch_row(db, "library_character", character_id)
    if target_row is None:
        raise Error("not_found", 404, resource="character", id=character_id)
    if not repository.principal_allows(user, target_row["series_id"]):
        raise Error("forbidden", 403)
    thresholds = similarity_thresholds(threshold)
    rows, truncated = _select_candidates(db, user, character_id, candidate_ids)
    command_raw = (os.getenv(_CMD_ENV) or "").strip()
    url_raw = (os.getenv(_URL_ENV) or "").strip()
    inline_images = bool(command_raw or url_raw)
    max_image_bytes = _max_image_bytes()
    target_doc = _character_document(
        data_root_path,
        target_row,
        inline_images=inline_images,
        max_image_bytes=max_image_bytes,
    )
    candidate_docs = [
        _character_document(
            data_root_path,
            row,
            inline_images=inline_images,
            max_image_bytes=max_image_bytes,
        )
        for row in rows
    ]
    return {
        "target_id": target_row["id"],
        "target_name": target_row["name"],
        "target_doc": target_doc,
        "candidate_docs": candidate_docs,
        "thresholds": thresholds,
        "truncated": truncated,
        "mode": mode,
        "include_details": include_details,
        "command_raw": command_raw,
        "url_raw": url_raw,
        "data_root_path": data_root_path,
    }


def finish_similarity(prepared: dict[str, Any]) -> dict[str, Any]:
    """Run the (possibly slow external/ffmpeg) scoring without any DB handle."""

    target_id = prepared["target_id"]
    target_name = prepared["target_name"]
    target_doc = prepared["target_doc"]
    candidate_docs = prepared["candidate_docs"]
    thresholds = prepared["thresholds"]
    truncated = prepared["truncated"]
    mode = prepared["mode"]
    include_details = prepared["include_details"]
    command_raw = prepared["command_raw"]
    url_raw = prepared["url_raw"]
    data_root_path = prepared["data_root_path"]
    backend = "local"
    provider = "tela"
    model = "local_feature_hash"
    model_version = "v1"
    semantic = False
    meta: dict[str, Any] = {}
    notes: list[str] = []
    score_entries: list[dict[str, Any]] = []
    if not candidate_docs:
        score_entries = []
    elif command_raw or url_raw:
        request_doc = {
            "schema": SCHEMA_REQUEST,
            "target_id": target_id,
            "target": target_doc,
            "candidates": candidate_docs,
            "pairs": [
                {
                    "id": f"{target_id}->{doc['id']}",
                    "target_id": target_id,
                    "candidate_id": doc["id"],
                }
                for doc in candidate_docs
            ],
            "options": {
                "mode": mode,
                "threshold": thresholds["duplicate"],
                "related_threshold": thresholds["related"],
                "include_details": include_details,
            },
            "data_root": str(data_root_path),
        }
        if command_raw:
            backend = "command"
            score_entries, meta = _run_command_backend(command_raw, request_doc)
        else:
            backend = "http"
            score_entries, meta = _run_http_backend(url_raw, request_doc)
        provider = meta.get("provider") or backend
        model = meta.get("model") or backend
        model_version = meta.get("model_version") or "v1"
        semantic = meta.get("semantic", True) is True
    else:
        notes.append(
            "no external similarity backend configured; using local "
            "deterministic text/image feature similarity (not a learned "
            "semantic embedding)"
        )
        for candidate_doc in candidate_docs:
            score, components = _local_score(target_doc, candidate_doc, mode=mode)
            entry: dict[str, Any] = {"candidate_id": candidate_doc["id"], "score": score}
            if include_details:
                entry["components"] = components
            score_entries.append(entry)
    by_id = {doc["id"]: doc for doc in candidate_docs}
    advisory = backend == "local" or not semantic
    reliability = "low" if advisory else "high"
    comparisons: list[dict[str, Any]] = []
    for entry in score_entries:
        candidate_doc = by_id[entry["candidate_id"]]
        score = float(entry["score"])
        suggestion = _suggestion_for(score, thresholds, advisory=advisory)
        comparison: dict[str, Any] = {
            "candidate": {
                "id": candidate_doc["id"],
                "name": candidate_doc["name"],
                "role": candidate_doc["role"],
                "status": candidate_doc["status"],
                "series_id": candidate_doc["series_id"],
                "reference_image_count": len(candidate_doc["reference_images"]),
            },
            "score": round(score, 4),
            "suggestion": suggestion,
            # In advisory mode the score is not a reliable duplicate decision,
            # so never report it as "within threshold".
            "within_threshold": (
                False if advisory else score >= thresholds["duplicate"]
            ),
            "advisory": advisory,
        }
        if include_details:
            if "components" in entry:
                comparison["components"] = entry["components"]
            if "details" in entry:
                comparison["details"] = entry["details"]
        comparisons.append(comparison)
    comparisons.sort(key=lambda item: (-item["score"], item["candidate"]["id"]))
    matching = [
        {
            "character_id": item["candidate"]["id"],
            "name": item["candidate"]["name"],
            "score": item["score"],
            "suggestion": item["suggestion"],
        }
        for item in comparisons
        if item["suggestion"] != "distinct"
    ]
    result: dict[str, Any] = {
        "character_id": target_id,
        "name": target_name,
        "mode": mode,
        "backend": backend,
        "provider": provider,
        "model": model,
        "model_version": model_version,
        "semantic": semantic,
        "reliability": reliability,
        "advisory": advisory,
        "thresholds": thresholds,
        "duplicate_threshold": thresholds["duplicate"],
        "related_threshold": thresholds["related"],
        "compared_count": len(comparisons),
        "truncated": truncated,
        "comparisons": comparisons,
        "best_match": comparisons[0] if comparisons else None,
        "suggestions": matching,
        "reference_images_considered": len(target_doc["reference_images"]),
        "missing_reference_images": target_doc["missing_reference_images"],
        "computed_at": now_iso(),
    }
    if meta.get("note"):
        notes.append(str(meta["note"]))
    if notes:
        result["notes"] = notes
    return result


def compute_character_similarity(
    db,
    data_root: Path | str,
    user: Principal,
    character_id: str,
    *,
    candidate_ids: list[str] | None = None,
    threshold: float | None = None,
    mode: str = "auto",
    include_details: bool = True,
) -> dict[str, Any]:
    prepared = prepare_similarity(
        db,
        data_root,
        user,
        character_id,
        candidate_ids=candidate_ids,
        threshold=threshold,
        mode=mode,
        include_details=include_details,
    )
    return finish_similarity(prepared)
