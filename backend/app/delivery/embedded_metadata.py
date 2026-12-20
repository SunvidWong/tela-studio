"""Embedded metadata helpers: MP4 ``comment`` JSON and PNG ``iTXt`` chunks.

The sidecar ``.sidecar.json`` stays the structured primary record in
tela-studio; this module writes a travelling copy *inside* the rendered file so
the parameters survive copying, renaming, upload and download:

* MP4: an ffmpeg stream-copy pass (no re-encode) writes the compact UTF-8 JSON
  envelope to the container ``comment`` tag (``-map_metadata 0`` preserves all
  other tags, ``-movflags +faststart`` keeps the file seek-friendly).  Reading
  uses ffprobe ``format_tags=comment`` and only recognises this project's
  envelope; any other comment is returned as ``raw``.
* PNG: pure-Python chunk rewriting.  The PNG signature is checked, every chunk
  CRC is validated, and an uncompressed ``iTXt`` chunk is inserted before
  ``IEND`` without touching ``IDAT`` bytes.  Reading supports uncompressed and
  zlib-compressed ``iTXt`` text.

All failures raise :class:`MetadataError` with a stable ``code`` and details
so callers can return structured errors.  No network, no shell, no Pillow.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EMBEDDED_SCHEMA_ID = "tela-studio.embedded/v1"
DEFAULT_PNG_KEY = "tela_studio"
MAX_COMMENT_BYTES = 16 * 1024
MAX_PNG_TEXT_BYTES = 64 * 1024
MAX_PNG_KEYWORD_BYTES = 79
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
FFMPEG_ENV_NAMES: tuple[str, ...] = ("TELA_FFMPEG", "FFMPEG_BIN")
FFPROBE_ENV_NAMES: tuple[str, ...] = ("TELA_FFPROBE", "FFPROBE_BIN")


class MetadataError(RuntimeError):
    """Structured embedded-metadata failure."""

    def __init__(self, code: str, message: str | None = None, **details: Any):
        self.code = code
        self.details = details
        super().__init__(message or code)

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "details": dict(self.details)}


# ---------------------------------------------------------------------------
# Metadata validation / JSON envelope
# ---------------------------------------------------------------------------

_SECRET_KEY_RE = re.compile(
    r"(^|_)(password|passwd|pwd|secret|secrets|token|tokens|authorization|credential|credentials|"
    r"cookie|cookies|session|apikey|api_key|access_key|secret_key|private_key|client_secret)(_|$)"
)
_SECRET_PAIR_RE = re.compile(r"(^|_)(api|access|secret|private|auth|client)_?(key|token|secret)(_|$)")
_SECRET_VALUE_RE = re.compile(
    r"(-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\bBearer\s+[A-Za-z0-9._\-]{8,}"
    r"|\b(?:sk|pk|ghp|gho|ghs|ghu|github_pat|xoxb|xoxp)[-_][A-Za-z0-9_\-]{10,}"
    r"|\bAKIA[0-9A-Z]{12,})"
)
_SAFE_NAME_RE = re.compile(r"[^a-z0-9]+")


def _normalize_secret_key(key: str) -> str:
    return _SAFE_NAME_RE.sub("_", key.casefold()).strip("_")


def find_secret_fields(value: Any, path: str = "") -> list[str]:
    """Return dotted paths of fields that look like secrets/credentials."""

    found: list[str] = []
    if isinstance(value, Mapping):
        for raw_key, item in value.items():
            key = str(raw_key)
            normalized = _normalize_secret_key(key)
            child_path = f"{path}.{key}" if path else key
            if _SECRET_KEY_RE.search(normalized) or _SECRET_PAIR_RE.search(normalized):
                found.append(child_path)
                continue
            found.extend(find_secret_fields(item, child_path))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found.extend(find_secret_fields(item, f"{path}[{index}]"))
    elif isinstance(value, str):
        if _SECRET_VALUE_RE.search(value):
            found.append(path or "<value>")
    return found


def assert_no_secrets(value: Any) -> None:
    hits = find_secret_fields(value)
    if hits:
        raise MetadataError(
            "secret_detected",
            "metadata looks like it contains credentials/secrets",
            fields=hits,
        )


def build_metadata_envelope(metadata: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(metadata, Mapping):
        raise MetadataError("invalid_metadata", "metadata must be a mapping")
    return {"schema": EMBEDDED_SCHEMA_ID, "data": dict(metadata)}


def serialize_metadata_comment(
    metadata: Mapping[str, Any],
    *,
    max_bytes: int = MAX_COMMENT_BYTES,
) -> str:
    """Serialise *metadata* into the compact JSON envelope for MP4 comment."""

    if not isinstance(metadata, Mapping):
        raise MetadataError("invalid_metadata", "metadata must be a mapping")
    assert_no_secrets(metadata)
    envelope = build_metadata_envelope(metadata)
    try:
        compact = json.dumps(
            envelope,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise MetadataError("invalid_metadata", f"metadata is not JSON-serialisable: {exc}") from exc
    size = len(compact.encode("utf8"))
    if size > max_bytes:
        raise MetadataError(
            "metadata_too_large",
            f"embedded metadata is {size} bytes, limit is {max_bytes}",
            size_bytes=size,
            limit_bytes=max_bytes,
        )
    return compact


@dataclass
class Mp4MetadataResult:
    present: bool = False
    recognized: bool = False
    raw: str | None = None
    data: dict[str, Any] | None = None
    schema: str | None = None
    reason: str | None = None

    def __bool__(self) -> bool:
        return self.recognized

    def to_dict(self) -> dict[str, Any]:
        return {
            "present": self.present,
            "recognized": self.recognized,
            "raw": self.raw,
            "data": self.data,
            "schema": self.schema,
            "reason": self.reason,
        }


def parse_metadata_comment(comment: str | None) -> Mp4MetadataResult:
    """Parse an MP4 ``comment`` tag; only our envelope is ``recognized``."""

    if comment is None or not comment.strip():
        return Mp4MetadataResult(present=False, recognized=False, reason="absent")
    raw = comment.strip()
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return Mp4MetadataResult(
            present=True, recognized=False, raw=raw, reason="not_json"
        )
    if not isinstance(parsed, dict):
        return Mp4MetadataResult(
            present=True, recognized=False, raw=raw, reason="not_project_json"
        )
    schema = parsed.get("schema")
    if not isinstance(schema, str) or not schema.startswith("tela-studio.embedded/"):
        return Mp4MetadataResult(
            present=True,
            recognized=False,
            raw=raw,
            schema=schema if isinstance(schema, str) else None,
            reason="not_project_json",
        )
    if schema != EMBEDDED_SCHEMA_ID:
        return Mp4MetadataResult(
            present=True,
            recognized=False,
            raw=raw,
            schema=schema,
            reason="unsupported_schema",
        )
    data = parsed.get("data")
    if not isinstance(data, dict):
        return Mp4MetadataResult(
            present=True,
            recognized=False,
            raw=raw,
            schema=schema,
            reason="invalid_payload",
        )
    return Mp4MetadataResult(
        present=True,
        recognized=True,
        raw=raw,
        data=data,
        schema=schema,
        reason=None,
    )


# ---------------------------------------------------------------------------
# MP4 metadata via ffmpeg / ffprobe (list argv, no shell)
# ---------------------------------------------------------------------------


def _resolve_binary(
    explicit: str | None,
    env_names: Sequence[str],
    default_name: str,
    code: str,
) -> str:
    if explicit:
        return explicit
    for name in env_names:
        value = os.environ.get(name)
        if value:
            return value
    found = shutil.which(default_name)
    if found:
        return found
    raise MetadataError(
        code,
        f"{default_name} binary not found (pass {default_name}_bin, set {env_names[0]} or PATH)",
        binary=default_name,
        searched=list(env_names),
    )


def build_mp4_metadata_command(
    src_mp4: str | Path,
    dst_mp4: str | Path,
    comment: str,
    *,
    keep_existing: bool = True,
    ffmpeg_bin: str = "ffmpeg",
) -> list[str]:
    """Pure argv builder for the stream-copy metadata write."""

    argv = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        str(src_mp4),
        "-map",
        "0",
        "-map_metadata",
        "0" if keep_existing else "-1",
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        "-metadata",
        f"comment={comment}",
        str(dst_mp4),
    ]
    return argv


def build_ffprobe_comment_command(
    path: str | Path, *, ffprobe_bin: str = "ffprobe"
) -> list[str]:
    return [
        ffprobe_bin,
        "-v",
        "error",
        "-show_entries",
        "format_tags=comment",
        "-of",
        "json",
        str(path),
    ]


def _run_tool(
    argv: list[str],
    *,
    timeout: float,
    unavailable_code: str,
    failed_code: str,
    tool_name: str,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
            shell=False,
            env=dict(env) if env is not None else None,
        )
    except FileNotFoundError as exc:
        raise MetadataError(
            unavailable_code,
            f"{tool_name} binary could not be started: {argv[0]}",
            binary=argv[0],
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise MetadataError(
            "ffmpeg_timeout" if unavailable_code != "ffprobe_unavailable" else "ffprobe_timeout",
            f"{tool_name} timed out after {timeout}s",
            timeout=timeout,
        ) from exc
    except OSError as exc:
        raise MetadataError(
            failed_code,
            f"failed to start {tool_name}: {exc}",
            binary=argv[0],
        ) from exc


def _stderr_tail(text: str | None, limit: int = 1200) -> str:
    value = (text or "").strip()
    return value[-limit:]


def write_mp4_metadata(
    src_mp4: str | Path,
    dst_mp4: str | Path,
    metadata: Mapping[str, Any],
    *,
    keep_existing: bool = True,
    timeout: float = 120.0,
    ffmpeg_bin: str | None = None,
    max_bytes: int = MAX_COMMENT_BYTES,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Write *metadata* into the MP4 ``comment`` tag with stream copy.

    ``src_mp4 == dst_mp4`` is safe: ffmpeg writes a sibling temp file first and
    the result is swapped in with :func:`os.replace`.
    """

    src = Path(src_mp4)
    dst = Path(dst_mp4)
    if not src.is_file():
        raise MetadataError("source_missing", f"source MP4 does not exist: {src}", path=str(src))
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    comment = serialize_metadata_comment(metadata, max_bytes=max_bytes)
    binary = _resolve_binary(ffmpeg_bin, FFMPEG_ENV_NAMES, "ffmpeg", "ffmpeg_unavailable")
    dst.parent.mkdir(parents=True, exist_ok=True)
    in_place = src.resolve() == dst.resolve()
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dst.stem}.meta-", suffix=dst.suffix or ".mp4", dir=str(dst.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        argv = build_mp4_metadata_command(
            src, tmp_path, comment, keep_existing=keep_existing, ffmpeg_bin=binary
        )
        proc = _run_tool(
            argv,
            timeout=timeout,
            unavailable_code="ffmpeg_unavailable",
            failed_code="ffmpeg_failed",
            tool_name="ffmpeg",
            env=env,
        )
        if proc.returncode != 0:
            raise MetadataError(
                "ffmpeg_failed",
                f"ffmpeg exited {proc.returncode}: {_stderr_tail(proc.stderr)}",
                returncode=proc.returncode,
                stderr_tail=_stderr_tail(proc.stderr),
            )
        if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise MetadataError("ffmpeg_failed", "ffmpeg produced an empty output file")
        os.replace(tmp_path, dst)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - best effort cleanup
            pass
        raise
    return {
        "ok": True,
        "src": str(src),
        "dst": str(dst),
        "schema": EMBEDDED_SCHEMA_ID,
        "comment_bytes": len(comment.encode("utf8")),
        "keep_existing": keep_existing,
        "in_place": in_place,
        "size_bytes": dst.stat().st_size,
    }


def read_mp4_metadata(
    path: str | Path,
    *,
    ffprobe_bin: str | None = None,
    timeout: float = 30.0,
    env: Mapping[str, str] | None = None,
) -> Mp4MetadataResult:
    """Read and parse the MP4 ``comment`` tag via ffprobe ``format_tags=comment``."""

    target = Path(path)
    if not target.is_file():
        raise MetadataError("source_missing", f"MP4 does not exist: {target}", path=str(target))
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    binary = _resolve_binary(ffprobe_bin, FFPROBE_ENV_NAMES, "ffprobe", "ffprobe_unavailable")
    argv = build_ffprobe_comment_command(target, ffprobe_bin=binary)
    proc = _run_tool(
        argv,
        timeout=timeout,
        unavailable_code="ffprobe_unavailable",
        failed_code="ffprobe_failed",
        tool_name="ffprobe",
        env=env,
    )
    if proc.returncode != 0:
        raise MetadataError(
            "ffprobe_failed",
            f"ffprobe exited {proc.returncode}: {_stderr_tail(proc.stderr)}",
            returncode=proc.returncode,
            stderr_tail=_stderr_tail(proc.stderr),
        )
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise MetadataError("ffprobe_parse_failed", f"invalid ffprobe JSON: {exc}") from exc
    tags: Any = {}
    if isinstance(payload, dict):
        format_info = payload.get("format")
        if isinstance(format_info, dict):
            tags = format_info.get("tags") or {}
    comment: str | None = None
    if isinstance(tags, Mapping):
        for key, value in tags.items():
            if str(key).casefold() == "comment" and isinstance(value, str):
                comment = value
                break
    return parse_metadata_comment(comment)


# ---------------------------------------------------------------------------
# PNG iTXt (pure Python, no Pillow)
# ---------------------------------------------------------------------------

_PNG_KEYWORD_RE = re.compile(r"[\x20-\x7e]{1," + str(MAX_PNG_KEYWORD_BYTES) + r"}")


class PngChunk:
    __slots__ = ("data", "offset", "raw", "type")

    def __init__(self, chunk_type: bytes, data: bytes, raw: bytes, offset: int):
        self.type = chunk_type
        self.data = data
        self.raw = raw
        self.offset = offset

    @property
    def type_name(self) -> str:
        return self.type.decode("latin-1")


@dataclass(frozen=True)
class PngTextEntry:
    keyword: str
    text: str
    compressed: bool = False
    compression_method: int = 0
    language_tag: str = ""
    translated_keyword: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "keyword": self.keyword,
            "text": self.text,
            "compressed": self.compressed,
            "compression_method": self.compression_method,
            "language_tag": self.language_tag,
            "translated_keyword": self.translated_keyword,
        }


def _validate_png_keyword(key: Any) -> str:
    if not isinstance(key, str):
        raise MetadataError("invalid_keyword", "PNG iTXt keyword must be a string")
    if not _PNG_KEYWORD_RE.fullmatch(key):
        raise MetadataError(
            "invalid_keyword",
            f"PNG iTXt keyword must be 1-{MAX_PNG_KEYWORD_BYTES} printable ASCII characters",
            key=key[:80],
        )
    if key != key.strip() or "  " in key:
        raise MetadataError(
            "invalid_keyword",
            "PNG iTXt keyword must not have leading/trailing or consecutive spaces",
        )
    return key


def _parse_png_chunks(data: bytes) -> list[PngChunk]:
    if not data.startswith(PNG_SIGNATURE):
        raise MetadataError("not_png", "file does not start with the PNG signature")
    chunks: list[PngChunk] = []
    pos = 8
    seen_iend = False
    total = len(data)
    while pos < total:
        if total - pos < 12:
            raise MetadataError("png_truncated", "PNG ends inside a chunk header", offset=pos)
        length = int.from_bytes(data[pos : pos + 4], "big")
        if length > 0x7FFFFFFF:
            raise MetadataError("png_invalid_chunk", "PNG chunk length is out of range", offset=pos)
        end = pos + 12 + length
        if end > total:
            raise MetadataError(
                "png_truncated",
                "PNG chunk extends past end of file",
                offset=pos,
                chunk_length=length,
            )
        chunk_type = data[pos + 4 : pos + 8]
        chunk_data = data[pos + 8 : pos + 8 + length]
        stored_crc = int.from_bytes(data[pos + 8 + length : end], "big")
        actual_crc = zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF
        if stored_crc != actual_crc:
            raise MetadataError(
                "png_crc_mismatch",
                f"CRC mismatch in {chunk_type.decode('latin-1', 'replace')} chunk",
                chunk=chunk_type.decode("latin-1", "replace"),
                offset=pos,
            )
        chunks.append(PngChunk(chunk_type, chunk_data, data[pos:end], pos))
        pos = end
        if chunk_type == b"IEND":
            if length != 0:
                raise MetadataError("png_invalid_iend", "IEND chunk must be empty", offset=pos)
            seen_iend = True
            break
    if not seen_iend:
        raise MetadataError("png_truncated", "PNG has no IEND chunk")
    if pos != total:
        raise MetadataError(
            "png_trailing_data",
            f"PNG has {total - pos} trailing byte(s) after IEND",
            trailing_bytes=total - pos,
        )
    return chunks


def _encode_png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    if len(data) > 0x7FFFFFFF:
        raise MetadataError("png_chunk_too_large", "chunk data exceeds PNG length limit")
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return len(data).to_bytes(4, "big") + chunk_type + data + crc.to_bytes(4, "big")


def _itxt_keyword(chunk_data: bytes) -> str:
    nul = chunk_data.find(b"\x00")
    if nul <= 0:
        raise MetadataError("png_invalid_itxt", "iTXt chunk has no keyword terminator")
    return chunk_data[:nul].decode("latin-1")


def _parse_itxt_entry(chunk_data: bytes) -> PngTextEntry:
    nul = chunk_data.find(b"\x00")
    if nul <= 0:
        raise MetadataError("png_invalid_itxt", "iTXt chunk has no keyword terminator")
    keyword = chunk_data[:nul].decode("latin-1")
    rest = chunk_data[nul + 1 :]
    if len(rest) < 2:
        raise MetadataError("png_invalid_itxt", "iTXt chunk is missing compression fields")
    compression_flag = rest[0]
    compression_method = rest[1]
    rest = rest[2:]
    lang_end = rest.find(b"\x00")
    if lang_end < 0:
        raise MetadataError("png_invalid_itxt", "iTXt chunk is missing language tag terminator")
    language_tag = rest[:lang_end].decode("latin-1")
    rest = rest[lang_end + 1 :]
    trans_end = rest.find(b"\x00")
    if trans_end < 0:
        raise MetadataError("png_invalid_itxt", "iTXt chunk is missing translated keyword terminator")
    try:
        translated = rest[:trans_end].decode("utf8")
    except UnicodeDecodeError as exc:
        raise MetadataError("png_invalid_utf8", "iTXt translated keyword is not valid UTF-8") from exc
    raw_text = rest[trans_end + 1 :]
    if compression_flag == 0:
        if compression_method != 0:
            raise MetadataError(
                "unsupported_itxt_compression",
                f"unsupported iTXt compression method {compression_method}",
                method=compression_method,
            )
        try:
            text = raw_text.decode("utf8")
        except UnicodeDecodeError as exc:
            raise MetadataError("png_invalid_utf8", "iTXt text is not valid UTF-8") from exc
    elif compression_flag == 1:
        if compression_method != 0:
            raise MetadataError(
                "unsupported_itxt_compression",
                f"unsupported iTXt compression method {compression_method}",
                method=compression_method,
            )
        try:
            text = zlib.decompress(raw_text).decode("utf8")
        except zlib.error as exc:
            raise MetadataError("png_invalid_compressed_text", "iTXt zlib payload is corrupt") from exc
        except UnicodeDecodeError as exc:
            raise MetadataError("png_invalid_utf8", "iTXt text is not valid UTF-8") from exc
    else:
        raise MetadataError(
            "unsupported_itxt_compression",
            f"unsupported iTXt compression flag {compression_flag}",
            flag=compression_flag,
        )
    return PngTextEntry(
        keyword=keyword,
        text=text,
        compressed=bool(compression_flag),
        compression_method=compression_method,
        language_tag=language_tag,
        translated_keyword=translated,
    )


def encode_png_itxt_chunk(
    key: str,
    text: str,
    *,
    max_text_bytes: int = MAX_PNG_TEXT_BYTES,
) -> bytes:
    """Build one complete uncompressed iTXt chunk (CRC included)."""

    keyword = _validate_png_keyword(key)
    if not isinstance(text, str):
        raise MetadataError("invalid_text", "PNG iTXt text must be a string")
    try:
        payload = text.encode("utf8")
    except UnicodeEncodeError as exc:
        raise MetadataError("invalid_text", f"text is not UTF-8 encodable: {exc}") from exc
    if len(payload) > max_text_bytes:
        raise MetadataError(
            "png_text_too_large",
            f"PNG iTXt text is {len(payload)} bytes, limit is {max_text_bytes}",
            size_bytes=len(payload),
            limit_bytes=max_text_bytes,
        )
    data = (
        keyword.encode("ascii")
        + b"\x00"
        + b"\x00"  # compression flag: uncompressed
        + b"\x00"  # compression method
        + b"\x00"  # language tag (empty)
        + b"\x00"  # translated keyword (empty)
        + payload
    )
    return _encode_png_chunk(b"iTXt", data)


def _read_bytes(path: str | Path, *, label: str) -> bytes:
    target = Path(path)
    if not target.is_file():
        raise MetadataError("source_missing", f"{label} does not exist: {target}", path=str(target))
    try:
        return target.read_bytes()
    except OSError as exc:
        raise MetadataError("read_failed", f"cannot read {target}: {exc}", path=str(target)) from exc


def _atomic_write_bytes(dst: Path, data: bytes) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dst.stem}.itxt-", suffix=dst.suffix or ".png", dir=str(dst.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dst)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - best effort cleanup
            pass
        raise


def write_png_itxt(
    src_png: str | Path,
    dst_png: str | Path,
    key: str,
    text: str,
    *,
    replace: bool = True,
    max_text_bytes: int = MAX_PNG_TEXT_BYTES,
) -> dict[str, Any]:
    """Insert (or replace) an uncompressed ``iTXt`` chunk before ``IEND``.

    Existing chunks (including ``IDAT`` bytes and their CRCs) are copied
    verbatim.  By default an existing ``iTXt`` with the same keyword is
    replaced (``replace=True``); pass ``replace=False`` to reject duplicates
    with ``MetadataError("duplicate_key")``.
    """

    src = Path(src_png)
    dst = Path(dst_png)
    keyword = _validate_png_keyword(key)
    new_chunk = encode_png_itxt_chunk(keyword, text, max_text_bytes=max_text_bytes)
    data = _read_bytes(src, label="source PNG")
    chunks = _parse_png_chunks(data)
    kept_raw: list[bytes] = []
    replaced = False
    for chunk in chunks:
        if chunk.type == b"iTXt":
            try:
                existing_key = _itxt_keyword(chunk.data)
            except MetadataError:
                existing_key = None
            if existing_key == keyword:
                if not replace:
                    raise MetadataError(
                        "duplicate_key",
                        f"PNG already contains an iTXt chunk with keyword {keyword!r}",
                        key=keyword,
                    )
                replaced = True
                continue
        kept_raw.append(chunk.raw)
    if not kept_raw or kept_raw[-1][4:8] != b"IEND":
        raise MetadataError("png_invalid_iend", "PNG does not end with IEND")
    out = PNG_SIGNATURE + b"".join(kept_raw[:-1]) + new_chunk + kept_raw[-1]
    _atomic_write_bytes(dst, out)
    return {
        "ok": True,
        "src": str(src),
        "dst": str(dst),
        "key": keyword,
        "text_bytes": len(text.encode("utf8")),
        "replaced": replaced,
        "in_place": src.resolve() == dst.resolve(),
        "size_bytes": len(out),
    }


def read_png_all_itxt(path: str | Path) -> list[PngTextEntry]:
    """Return all parsed iTXt entries in file order."""

    data = _read_bytes(path, label="PNG")
    chunks = _parse_png_chunks(data)
    entries: list[PngTextEntry] = []
    for chunk in chunks:
        if chunk.type == b"iTXt":
            entries.append(_parse_itxt_entry(chunk.data))
    return entries


def read_png_itxt(path: str | Path, key: str) -> str | None:
    """Return the UTF-8 text stored under *key*, or ``None`` when absent."""

    keyword = _validate_png_keyword(key)
    for entry in read_png_all_itxt(path):
        if entry.keyword == keyword:
            return entry.text
    return None


def read_png_itxt_map(path: str | Path) -> dict[str, str]:
    """Return ``{keyword: text}`` for all iTXt chunks (last duplicate wins)."""

    result: dict[str, str] = {}
    for entry in read_png_all_itxt(path):
        result[entry.keyword] = entry.text
    return result


__all__ = [
    "DEFAULT_PNG_KEY",
    "EMBEDDED_SCHEMA_ID",
    "FFMPEG_ENV_NAMES",
    "FFPROBE_ENV_NAMES",
    "MAX_COMMENT_BYTES",
    "MAX_PNG_TEXT_BYTES",
    "MetadataError",
    "Mp4MetadataResult",
    "PngChunk",
    "PngTextEntry",
    "assert_no_secrets",
    "build_ffprobe_comment_command",
    "build_metadata_envelope",
    "build_mp4_metadata_command",
    "encode_png_itxt_chunk",
    "find_secret_fields",
    "parse_metadata_comment",
    "read_mp4_metadata",
    "read_png_all_itxt",
    "read_png_itxt",
    "read_png_itxt_map",
    "serialize_metadata_comment",
    "write_mp4_metadata",
    "write_png_itxt",
]
