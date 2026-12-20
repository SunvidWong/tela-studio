"""Digest storage for render reference inputs (issue #57a).

``refs`` submitted to ``POST /api/v1/renders`` are often large ``data:`` URIs
(hundreds of KB to a few MB).  Persisting the raw URI in the render record,
the generation sidecar and the job payload made ``r_*.sidecar.json``,
``render_final.json`` and ``job_final.json`` ~1.9 MB each.  This module stores
the decoded bytes in a content-addressed blob store under
``<output_dir>/refs/`` and keeps only a small digest descriptor in every
persisted record:

* ``{"type": "data_uri", "sha256": "...", "bytes": 699044,
     "content_type": "image/png", "filename": "ref.png", "chars": 932844}``
* ``{"type": "text", "sha256": "...", "bytes": ..., "content_type":
     "text/plain", "filename": null, "chars": ...}`` for over-long non-data
    refs.

Short non-data refs (paths, asset ids) stay plain strings for backward
compatibility.  The job payload spec stores short ``refstore://<sha256>``
tokens; :func:`resolve_refs` rebuilds the original data URI (or text) right
before the engine adapter is called, so the raw URI is never persisted in
SQLite or API/sidecar records.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, unquote_to_bytes

REF_STORE_PREFIX = "refstore://"
REF_INLINE_MAX_CHARS = 512
REF_MAX_CHARS = 16 * 1024 * 1024
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class RefError(ValueError):
    """Invalid or missing stored reference input."""


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.part")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def decode_data_uri(value: str) -> tuple[str, str | None, bytes]:
    """Decode ``data:<mime>[;name=file];base64,<payload>`` into bytes.

    Returns ``(content_type, filename_or_none, bytes)``.  Raises
    :class:`RefError` for malformed data URIs instead of letting a bad URI
    reach the engine.
    """
    if not isinstance(value, str) or not value.startswith("data:"):
        raise RefError("not a data URI")
    header, separator, payload = value[5:].partition(",")
    if not separator:
        raise RefError("data URI is missing the ',' payload separator")
    pieces = header.split(";")
    content_type = pieces[0].strip().lower() or "text/plain"
    is_base64 = False
    filename: str | None = None
    for param in pieces[1:]:
        key, _, raw_value = param.partition("=")
        key = key.strip().lower()
        raw_value = raw_value.strip().strip('"')
        if key == "base64" and not raw_value:
            is_base64 = True
        elif key in ("name", "filename") and raw_value:
            filename = unquote(raw_value)
    if is_base64:
        cleaned = "".join(payload.split())
        try:
            data = base64.b64decode(cleaned, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise RefError(f"data URI has invalid base64 payload: {exc}") from exc
    else:
        data = unquote_to_bytes(payload)
    return content_type, filename, data


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _descriptor(
    *,
    kind: str,
    sha256: str,
    data: bytes,
    content_type: str,
    filename: str | None,
    chars: int,
) -> dict[str, Any]:
    return {
        "type": kind,
        "sha256": sha256,
        "bytes": len(data),
        "content_type": content_type,
        "filename": filename,
        "chars": chars,
    }


def _write_blob(
    root: Path, sha256: str, data: bytes, meta: Mapping[str, Any]
) -> None:
    blob_path = root / f"{sha256}.bin"
    meta_path = root / f"{sha256}.json"
    if not blob_path.is_file():
        _atomic_write_bytes(blob_path, data)
    if not meta_path.is_file():
        encoded = json.dumps(dict(meta), sort_keys=True, indent=2).encode("utf-8")
        _atomic_write_bytes(meta_path, encoded)


def _load_blob(root: Path, sha256: str) -> tuple[bytes, dict[str, Any]]:
    if not _SHA_RE.match(sha256):
        raise RefError(f"invalid stored ref digest: {sha256!r}")
    meta_path = root / f"{sha256}.json"
    blob_path = root / f"{sha256}.bin"
    if not meta_path.is_file() or not blob_path.is_file():
        raise RefError(f"stored ref blob not found: {REF_STORE_PREFIX}{sha256}")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RefError(f"stored ref metadata unreadable: {sha256}") from exc
    if not isinstance(meta, dict):
        raise RefError(f"stored ref metadata is not an object: {sha256}")
    try:
        data = blob_path.read_bytes()
    except OSError as exc:
        raise RefError(f"stored ref blob unreadable: {sha256}") from exc
    if _sha256_hex(data) != sha256:
        raise RefError(f"stored ref blob checksum mismatch: {sha256}")
    return data, meta


def _descriptor_from_meta(sha256: str, data: bytes, meta: Mapping[str, Any]) -> dict[str, Any]:
    return _descriptor(
        kind=str(meta.get("type") or "data_uri"),
        sha256=sha256,
        data=data,
        content_type=str(meta.get("content_type") or "application/octet-stream"),
        filename=(
            str(meta.get("filename"))
            if isinstance(meta.get("filename"), str)
            else None
        ),
        chars=int(meta.get("chars") or 0),
    )


def materialize_refs(
    refs: Sequence[Any], *, root: str | os.PathLike[str]
) -> tuple[tuple[str, ...], list[Any]]:
    """Store data-URI/large refs as blobs; return ``(engine_tokens, stored)``.

    ``engine_tokens`` are short strings (``refstore://<sha256>`` or unchanged
    short refs) that are safe to persist in the job payload.  ``stored`` is
    the digest descriptor list persisted in the render record/sidecar.
    """
    store_root = Path(root)
    tokens: list[str] = []
    stored: list[Any] = []
    for raw_ref in refs:
        if isinstance(raw_ref, Mapping):
            sha = raw_ref.get("sha256")
            if not isinstance(sha, str) or not sha:
                raise RefError("ref descriptor is missing sha256")
            data, meta = _load_blob(store_root, sha)
            tokens.append(f"{REF_STORE_PREFIX}{sha}")
            stored.append(_descriptor_from_meta(sha, data, meta))
            continue
        if not isinstance(raw_ref, str) or not raw_ref:
            raise RefError("refs must be non-empty strings")
        if len(raw_ref) > REF_MAX_CHARS:
            raise RefError(
                f"ref exceeds maximum length ({len(raw_ref)} > {REF_MAX_CHARS} chars)"
            )
        if raw_ref.startswith(REF_STORE_PREFIX):
            sha = raw_ref[len(REF_STORE_PREFIX) :]
            data, meta = _load_blob(store_root, sha)
            tokens.append(raw_ref)
            stored.append(_descriptor_from_meta(sha, data, meta))
            continue
        if raw_ref.startswith("data:"):
            content_type, filename, data = decode_data_uri(raw_ref)
            if not data:
                raise RefError("data URI payload is empty")
            sha = _sha256_hex(data)
            meta = _descriptor(
                kind="data_uri",
                sha256=sha,
                data=data,
                content_type=content_type,
                filename=filename,
                chars=len(raw_ref),
            )
            _write_blob(store_root, sha, data, meta)
            tokens.append(f"{REF_STORE_PREFIX}{sha}")
            stored.append(meta)
            continue
        if len(raw_ref) <= REF_INLINE_MAX_CHARS:
            tokens.append(raw_ref)
            stored.append(raw_ref)
            continue
        data = raw_ref.encode("utf-8")
        sha = _sha256_hex(data)
        meta = _descriptor(
            kind="text",
            sha256=sha,
            data=data,
            content_type="text/plain",
            filename=None,
            chars=len(raw_ref),
        )
        _write_blob(store_root, sha, data, meta)
        tokens.append(f"{REF_STORE_PREFIX}{sha}")
        stored.append(meta)
    return tuple(tokens), stored


def resolve_refs(
    refs: Sequence[Any], *, root: str | os.PathLike[str]
) -> tuple[str, ...]:
    """Rehydrate persisted ref tokens for the engine adapter call."""
    store_root = Path(root)
    resolved: list[str] = []
    for ref in refs:
        if isinstance(ref, str) and ref.startswith(REF_STORE_PREFIX):
            sha = ref[len(REF_STORE_PREFIX) :]
            data, meta = _load_blob(store_root, sha)
            kind = meta.get("type")
            if kind == "text":
                try:
                    resolved.append(data.decode("utf-8"))
                except UnicodeDecodeError as exc:
                    raise RefError(f"stored text ref is not UTF-8: {sha}") from exc
            else:
                content_type = str(meta.get("content_type") or "application/octet-stream")
                encoded = base64.b64encode(data).decode("ascii")
                filename = meta.get("filename")
                name_param = (
                    f";name={quote(str(filename), safe='')}"
                    if isinstance(filename, str) and filename
                    else ""
                )
                resolved.append(f"data:{content_type}{name_param};base64,{encoded}")
            continue
        if not isinstance(ref, str) or not ref:
            raise RefError("refs must be non-empty strings")
        resolved.append(ref)
    return tuple(resolved)


def summarize_ref(value: Any) -> Any:
    """Return a compact, safe representation of one ref for engine sidecars."""
    if not isinstance(value, str):
        return value
    if value.startswith("data:"):
        try:
            content_type, filename, data = decode_data_uri(value)
        except RefError:
            suffix = "..." if len(value) > 120 else ""
            return value[:120] + suffix
        if not data:
            suffix = "..." if len(value) > 120 else ""
            return value[:120] + suffix
        return _descriptor(
            kind="data_uri",
            sha256=_sha256_hex(data),
            data=data,
            content_type=content_type,
            filename=filename,
            chars=len(value),
        )
    if len(value) <= REF_INLINE_MAX_CHARS:
        return value
    data = value.encode("utf-8")
    return _descriptor(
        kind="text",
        sha256=_sha256_hex(data),
        data=data,
        content_type="text/plain",
        filename=None,
        chars=len(value),
    )
