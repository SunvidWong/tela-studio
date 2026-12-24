"""ASCII path aliases for Windows tela/ffmpeg runs (P0-3).

Fact source
-----------
``REPORT.md`` (H3-tela-Studio analysis) §2 P0-3, §5.2 and §6: tela/ffmpeg open
files through the Windows local code page, while the workbench passes UTF-8.
Non-ASCII paths (a local workbench root such as ``D:\\TelaStudio``, Chinese model/media/output/cache/TEMP
names) can then fail with ``error 1113`` or ``No mapping for the Unicode
character exists in the target multi-byte code page``.

This module implements an independent, original alias layer:

* POSIX/macOS: :func:`to_ascii_path` is a no-op and returns the input
  unchanged (same text, not resolved or absolutised).
* Windows, already all-ASCII: return the input unchanged.
* Windows, non-ASCII directory: create a directory *junction* inside
  ``alias_root`` (default ``<data_root>/cache/path-aliases``).  A junction
  takes no extra space, leaves the original folder untouched and needs no
  administrator rights.
* Windows, non-ASCII file: create a same-volume hard link with an ASCII-safe
  filename inside ``alias_root``.  The filename keeps the original extension,
  a recognisable ASCII prefix and an 8-hex SHA-1 suffix.  If hard linking is
  impossible (exFAT/FAT/other volume) and the file is at most
  :data:`MAX_COPY_BYTES` (4 GiB), the file is copied into the alias cache.
* Aliases live in a deterministic, content/path-addressed cache, so repeated
  calls for the same source path reuse the existing alias.  Failures never
  raise: they return the original path plus a structured ``reason`` on
  :class:`AliasResult`.
* :func:`cleanup_aliases` only removes links/reparse points and regular files
  with ``st_nlink > 1`` by default; it never deletes a single-link real file
  and never traverses a symlink/junction.
* :func:`cleanup_anchor` removes the ``root-<digest>`` ASCII junction anchor
  created for a non-ASCII alias root without touching the physical alias root.

All OS/Win32 calls are isolated in :class:`PathOps` so the decision logic is
unit-testable on any OS via injection.  Real Windows junction/hard-link tests
are marked ``skipif`` in the test-suite.

License note: the upstream repository has no LICENSE and is all-rights
reserved.  Only facts and ideas from REPORT.md were used; no upstream code,
text, images or fonts were copied.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

ALIAS_DIRS_SUBDIR = "dirs"
ALIAS_FILES_SUBDIR = "files"
ALIAS_ROOT_SUBDIR: tuple[str, str] = ("cache", "path-aliases")
MAX_COPY_BYTES = 4 * 1024**3
DEFAULT_HASH_LEN = 8
ALIAS_DIGEST_LEN = 10
MIN_HASH_LEN = 6
MAX_HASH_LEN = 10
MAX_BASENAME_LEN = 120

AliasKind = Literal["noop", "dir-junction", "file-hardlink", "file-copy", "fallback"]

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_ASCII_FILENAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")
_SENSITIVE_ARG_FLAGS = frozenset(
    {"--api-key", "--token", "--password", "--secret", "--key", "--apikey", "--auth"}
)

# Env vars from the workbench/env.ps1 layout (guards.PATHS) that are directories.
TELA_PATH_ENV_DIRS: tuple[str, ...] = (
    "TELA_WORKBENCH_ROOT",
    "TMP",
    "TEMP",
    "TMPDIR",
    "HF_HOME",
    "TORCH_HOME",
    "CUDA_CACHE_PATH",
    "TRITON_CACHE_DIR",
    "PYTHONPYCACHEPREFIX",
    "PIP_CACHE_DIR",
    "npm_config_cache",
    "NODE_COMPILE_CACHE",
    "OLLAMA_MODELS",
    "H3_MODELS",
    "H3_CACHE",
    "TELA_OUTPUT_DIR",
    "TELA_MODELS",
    "TELA_CACHE",
    "TELA_SPILL_DIR",
    "TELA_CONVERTED_DIR",
)
# Path-valued env vars that point at files (preset/config/converted preset).
TELA_PATH_ENV_FILES: tuple[str, ...] = (
    "TELA_PRESET",
    "TELA_MODELS_PRESET",
    "TELA_CONVERTED_PRESET",
    "TELA_PROFILE",
)
TELA_PATH_ENV_KEYS: tuple[str, ...] = TELA_PATH_ENV_DIRS + TELA_PATH_ENV_FILES


def _is_ascii_text(text: str) -> bool:
    try:
        text.encode("ascii")
    except UnicodeEncodeError:
        return False
    return True


def _needs_alias(path: str | os.PathLike[str]) -> bool:
    """Return True when *path* contains any non-ASCII code point."""
    text = os.fspath(path)
    if isinstance(text, bytes):
        text = os.fsdecode(text)
    return not _is_ascii_text(str(text))


def _short_hash(key: str, length: int = DEFAULT_HASH_LEN) -> str:
    if not MIN_HASH_LEN <= length <= MAX_HASH_LEN:
        raise ValueError(f"hash length must be between {MIN_HASH_LEN} and {MAX_HASH_LEN}")
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:length]


def _is_valid_ascii_filename(name: str) -> bool:
    if not name or name in (".", ".."):
        return False
    if not _ASCII_FILENAME_RE.fullmatch(name):
        return False
    if name.endswith("."):
        return False
    stem = name.split(".", 1)[0]
    return stem.upper() not in _WINDOWS_RESERVED_NAMES


def _ascii_safe_name(name: str, *, key: str | None = None, hash_len: int = DEFAULT_HASH_LEN) -> str:
    """Build an ASCII-safe alias filename.

    * ASCII-safe names are returned unchanged (the parent digest directory
      already isolates aliases of different source paths).
    * Non-ASCII names keep the original (ASCII) extension, a recognisable
      ASCII alphanumeric prefix from the stem (``v2``, ``prompt`` ...), and a
      ``-<8 hex>`` suffix derived from *key* (usually the absolute source
      path).  If no ASCII prefix exists, ``file`` is used.
    * The result is always a single Windows-safe component: no separators, no
      ``..``, no trailing dot/space, no reserved device name, bounded length.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("name must be a non-empty string")
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    if _is_valid_ascii_filename(base):
        return base

    if "." in base and not base.startswith("."):
        stem, _, ext = base.rpartition(".")
    else:
        stem, ext = base, ""
    suffix = ""
    if ext:
        cleaned_ext = re.sub(r"[^A-Za-z0-9]+", "", ext)[:16]
        if cleaned_ext:
            suffix = "." + cleaned_ext

    sanitized = "".join(
        ch if (ch.isascii() and (ch.isalnum() or ch in "._-")) else "_" for ch in stem
    )
    sanitized = re.sub(r"_+", "_", sanitized).strip("._-")
    prefix = sanitized[:40].strip("._-")
    if not prefix:
        prefix = "file"
    if prefix.upper() in _WINDOWS_RESERVED_NAMES:
        prefix = f"file-{prefix}"

    digest = _short_hash(key if key is not None else base, hash_len)
    max_prefix = MAX_BASENAME_LEN - len(digest) - len(suffix) - 1
    prefix = prefix[: max(1, max_prefix)].strip("._-") or "file"
    result = f"{prefix}-{digest}{suffix}"
    if len(result) > MAX_BASENAME_LEN:
        # Extremely long suffix guard; cleaned_ext is already <= 16 chars.
        result = f"{prefix[:20]}-{digest}{suffix[: MAX_BASENAME_LEN - len(digest) - 21]}"
    return result


# Public aliases for discoverability (the pure helpers keep the documented
# underscore names used by tests).
ascii_safe_name = _ascii_safe_name
needs_alias = _needs_alias


def _canonical_key(text: str, ops: PathOps) -> str:
    normalized = ops.normcase(ops.abspath(text)).replace("\\", "/")
    return unicodedata.normalize("NFC", normalized)


def _path_digest(text: str, ops: PathOps, length: int = ALIAS_DIGEST_LEN) -> str:
    if not MIN_HASH_LEN <= length <= MAX_HASH_LEN:
        raise ValueError(f"digest length must be between {MIN_HASH_LEN} and {MAX_HASH_LEN}")
    return hashlib.sha1(_canonical_key(text, ops).encode("utf-8")).hexdigest()[:length]


def default_alias_root(data_root: str | os.PathLike[str]) -> Path:
    """Default alias root: ``<data_root>/cache/path-aliases`` (never ProgramData)."""
    return Path(os.fspath(data_root)) / ALIAS_ROOT_SUBDIR[0] / ALIAS_ROOT_SUBDIR[1]


class PathOps:
    """Injectable wrapper around path/Win32 primitives used by this module.

    Tests on non-Windows simulate Windows by passing ``PathOps(platform="win32")``
    and overriding :meth:`create_junction` / codepage probes; no real Win32 API
    is touched by the pure decision logic.
    """

    def __init__(self, *, platform: str | None = None, os_name: str | None = None) -> None:
        self.platform = sys.platform if platform is None else platform
        self.os_name = os.name if os_name is None else os_name

    def is_windows(self) -> bool:
        return self.platform.startswith("win") or self.os_name == "nt"

    def abspath(self, path: str | os.PathLike[str]) -> str:
        return os.path.abspath(os.fspath(path))

    def realpath(self, path: str | os.PathLike[str]) -> str:
        return os.path.realpath(os.fspath(path))

    def normcase(self, path: str) -> str:
        return os.path.normcase(path)

    def exists(self, path: str | os.PathLike[str]) -> bool:
        return os.path.exists(os.fspath(path))

    def lexists(self, path: str | os.PathLike[str]) -> bool:
        return os.path.lexists(os.fspath(path))

    def is_dir(self, path: str | os.PathLike[str]) -> bool:
        return os.path.isdir(os.fspath(path))

    def is_file(self, path: str | os.PathLike[str]) -> bool:
        return os.path.isfile(os.fspath(path))

    def is_symlink(self, path: str | os.PathLike[str]) -> bool:
        try:
            return os.path.islink(os.fspath(path))
        except OSError:
            return False

    def is_junction(self, path: str | os.PathLike[str]) -> bool:
        checker = getattr(os.path, "isjunction", None)
        if checker is None:
            return False
        try:
            return bool(checker(os.fspath(path)))
        except OSError:
            return False

    def is_reparse_point(self, path: str | os.PathLike[str]) -> bool:
        raw = os.fspath(path)
        try:
            if os.path.islink(raw):
                return True
        except OSError:
            pass
        if self.is_junction(raw):
            return True
        if self.is_windows() or os.name == "nt":
            try:
                st = os.lstat(raw)
            except OSError:
                return False
            attrs = getattr(st, "st_file_attributes", 0)
            flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            return bool(attrs & flag)
        return False

    def link_target(self, path: str | os.PathLike[str]) -> str | None:
        try:
            target = os.readlink(os.fspath(path))
        except (OSError, ValueError):
            return None
        if target.startswith("\\\\?\\"):
            target = target[4:]
        if target.startswith("\\??\\"):
            target = target[4:]
        return target

    def same_target(self, link_path: str | os.PathLike[str], target: str | os.PathLike[str]) -> bool:
        link_real = self.normcase(self.realpath(link_path).replace("\\", "/").rstrip("/"))
        target_real = self.normcase(self.realpath(target).replace("\\", "/").rstrip("/"))
        if link_real and link_real == target_real:
            return True
        link_raw = self.link_target(link_path)
        if link_raw is None:
            return False
        if os.path.isabs(link_raw):
            resolved_link = link_raw
        else:
            link_parent = os.path.dirname(self.abspath(os.fspath(link_path)))
            resolved_link = os.path.join(link_parent, link_raw)
        return self.normcase(self.abspath(resolved_link).replace("\\", "/").rstrip("/")) == self.normcase(
            self.abspath(target).replace("\\", "/").rstrip("/")
        )

    def same_file(self, first: str | os.PathLike[str], second: str | os.PathLike[str]) -> bool:
        try:
            return os.path.samefile(os.fspath(first), os.fspath(second))
        except OSError:
            return False

    def lstat(self, path: str | os.PathLike[str]) -> os.stat_result:
        return os.lstat(os.fspath(path))

    def stat(self, path: str | os.PathLike[str]) -> os.stat_result:
        return os.stat(os.fspath(path))

    def file_size(self, path: str | os.PathLike[str]) -> int:
        return os.stat(os.fspath(path)).st_size

    def mtime_ns(self, path: str | os.PathLike[str]) -> int:
        return os.stat(os.fspath(path)).st_mtime_ns

    def nlink(self, path: str | os.PathLike[str]) -> int:
        return os.lstat(os.fspath(path)).st_nlink

    def mkdirs(self, path: str | os.PathLike[str]) -> None:
        os.makedirs(os.fspath(path), exist_ok=True)

    def unlink(self, path: str | os.PathLike[str]) -> None:
        os.unlink(os.fspath(path))

    def rmdir(self, path: str | os.PathLike[str]) -> None:
        os.rmdir(os.fspath(path))

    def scandir(self, path: str | os.PathLike[str]) -> list[os.DirEntry[str]]:
        with os.scandir(os.fspath(path)) as iterator:
            return list(iterator)

    def copy_file(self, source: str | os.PathLike[str], dest: str | os.PathLike[str]) -> None:
        shutil.copy2(os.fspath(source), os.fspath(dest))

    def replace(self, source: str | os.PathLike[str], dest: str | os.PathLike[str]) -> None:
        os.replace(os.fspath(source), os.fspath(dest))

    def create_hardlink(self, source: str | os.PathLike[str], dest: str | os.PathLike[str]) -> None:
        os.link(os.fspath(source), os.fspath(dest))

    def create_junction(self, source: str | os.PathLike[str], dest: str | os.PathLike[str]) -> None:
        """Create a Windows directory junction ``dest -> source``.

        Prefers ``_winapi.CreateJunction`` and falls back to ``cmd /c mklink /J``.
        Junctions need no administrator rights and do not copy data.
        """
        if not self.is_windows():
            raise OSError("directory junctions require Windows")
        source_abs = self.abspath(source)
        dest_abs = self.abspath(dest)
        winapi_error: BaseException | None = None
        try:
            import _winapi  # type: ignore[import-not-found]
        except Exception as exc:  # pragma: no cover - import only exists on Windows
            winapi_error = exc
        else:
            creator = getattr(_winapi, "CreateJunction", None)
            if creator is not None:
                try:
                    creator(source_abs, dest_abs)
                    return
                except OSError as exc:  # pragma: no cover - Windows only
                    winapi_error = exc
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", dest_abs, source_abs],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise OSError(f"mklink /J failed ({proc.returncode}): {detail}") from winapi_error

    def get_acp(self) -> int | None:
        try:  # pragma: no cover - Windows only
            import ctypes

            return int(ctypes.windll.kernel32.GetACP())
        except Exception:
            return None

    def get_oemcp(self) -> int | None:
        try:  # pragma: no cover - Windows only
            import ctypes

            return int(ctypes.windll.kernel32.GetOEMCP())
        except Exception:
            return None

    def windows_build_number(self) -> int | None:
        try:  # pragma: no cover - Windows only
            version = sys.getwindowsversion()
            return int(version.build)
        except Exception:
            pass
        try:  # pragma: no cover - fallback for non-standard Windows/Python
            import platform

            match = re.search(r"build\s+(\d+)", platform.version())
            return int(match.group(1)) if match else None
        except Exception:
            return None


def _is_forbidden_alias_root(path_text: str | os.PathLike[str]) -> bool:
    normalized = os.fspath(path_text).replace("\\", "/").rstrip("/").lower()
    if normalized.startswith("//?/"):
        normalized = normalized[4:]
    if len(normalized) >= 2 and normalized[1] == ":":
        rest = normalized[2:]
        if rest == "/programdata" or rest.startswith("/programdata/"):
            return True
        if rest == "/windows" or rest.startswith("/windows/"):
            return True
    return False


def _is_within(child: str | os.PathLike[str], root: str | os.PathLike[str], ops: PathOps) -> bool:
    child_real = ops.normcase(ops.realpath(child)).replace("\\", "/").rstrip("/")
    root_real = ops.normcase(ops.realpath(root)).replace("\\", "/").rstrip("/")
    if not child_real or not root_real:
        return False
    return child_real == root_real or child_real.startswith(root_real + "/")


def _ensure_safe_dir(path: Path, root: Path, ops: PathOps) -> bool:
    """Create *path* under *root*, refusing any symlink/reparse component."""
    root_s = str(root)
    path_s = str(path)
    try:
        rel = os.path.relpath(path_s, root_s)
    except ValueError:
        return False
    if rel == os.curdir:
        parts: tuple[str, ...] = ()
    elif rel == os.pardir or rel.startswith(os.pardir + os.sep) or os.path.isabs(rel):
        return False
    else:
        parts = Path(rel).parts
    current = root_s
    for part in parts:
        if part in ("", ".", "..") or "/" in part or "\\" in part:
            return False
        current = os.path.join(current, part)
        if ops.lexists(current):
            if ops.is_reparse_point(current):
                return False
            if not ops.is_dir(current):
                return False
    try:
        ops.mkdirs(path_s)
    except OSError:
        return False
    if not ops.is_dir(path_s):
        return False
    return _is_within(path_s, root_s, ops)


@dataclass(frozen=True)
class AliasResult:
    """Outcome of :func:`to_ascii_path_info` (never raises on alias failure)."""

    source: str
    path: str
    kind: AliasKind
    aliased: bool
    reused: bool = False
    reason: str | None = None
    source_abspath: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "path": self.path,
            "kind": self.kind,
            "aliased": self.aliased,
            "reused": self.reused,
            "reason": self.reason,
            "source_abspath": self.source_abspath,
        }


def _fallback(source: str, reason: str, source_abspath: str | None = None) -> AliasResult:
    return AliasResult(
        source=source,
        path=source,
        kind="fallback",
        aliased=False,
        reused=False,
        reason=reason,
        source_abspath=source_abspath,
    )


def _resolve_alias_root(
    alias_root: str | os.PathLike[str] | None,
    data_root: str | os.PathLike[str] | None,
    ops: PathOps,
) -> tuple[str | None, str | None]:
    if alias_root is not None and os.fspath(alias_root):
        raw = os.fspath(alias_root)
    elif data_root is not None and os.fspath(data_root):
        raw = os.fspath(default_alias_root(data_root))
    elif os.environ.get("TELA_PATH_ALIAS_ROOT"):
        raw = os.environ["TELA_PATH_ALIAS_ROOT"]
    elif os.environ.get("TELA_DATA_ROOT"):
        raw = os.fspath(default_alias_root(os.environ["TELA_DATA_ROOT"]))
    else:
        return None, "alias_root_missing"
    if not isinstance(raw, str):
        raw = os.fsdecode(raw)
    if not raw.strip():
        return None, "alias_root_missing"
    if _is_forbidden_alias_root(raw):
        return None, "alias_root_forbidden"
    absolute = ops.abspath(raw)
    if _is_forbidden_alias_root(absolute):
        return None, "alias_root_forbidden"
    return absolute, None


def _prepare_alias_root(
    root_abs: str,
    anchor_root: str | os.PathLike[str] | None,
    ops: PathOps,
) -> tuple[str | None, str | None]:
    if _is_ascii_text(root_abs):
        if ops.lexists(root_abs):
            if ops.is_reparse_point(root_abs) or not ops.is_dir(root_abs):
                return None, "unsafe_alias_root"
        try:
            ops.mkdirs(root_abs)
        except OSError:
            return None, "alias_root_unwritable"
        return root_abs, None

    # The physical alias root itself has non-ASCII components (for example
    # <workbench-root>\cache\path-aliases).  Keep the physical storage there, but
    # expose it through an ASCII junction anchor on the same drive so every
    # returned alias path is pure ASCII.
    if ops.lexists(root_abs) and (ops.is_reparse_point(root_abs) or not ops.is_dir(root_abs)):
        return None, "unsafe_alias_root"
    try:
        ops.mkdirs(root_abs)
    except OSError:
        return None, "alias_root_unwritable"
    anchor_parent, reason = _resolve_anchor_parent(root_abs, anchor_root, ops)
    if reason is not None:
        return None, reason
    assert anchor_parent is not None
    try:
        ops.mkdirs(anchor_parent)
    except OSError:
        return None, "anchor_root_unwritable"
    anchor = os.path.join(anchor_parent, f"root-{_path_digest(root_abs, ops)}")
    if ops.lexists(anchor):
        if ops.is_reparse_point(anchor) and ops.same_target(anchor, root_abs):
            return anchor, None
        return None, "alias_root_conflict"
    try:
        ops.create_junction(root_abs, anchor)
    except OSError:
        return None, "anchor_junction_failed"
    if not _is_ascii_text(anchor):
        return None, "anchor_not_ascii"
    return anchor, None


def _resolve_anchor_parent(
    root_abs: str,
    anchor_root: str | os.PathLike[str] | None,
    ops: PathOps,
) -> tuple[str | None, str | None]:
    """Resolve the ASCII parent directory that holds the alias-root anchors."""
    if anchor_root is not None and os.fspath(anchor_root):
        anchor_parent = ops.abspath(anchor_root)
    else:
        drive = ""
        if len(root_abs) >= 2 and root_abs[1] == ":":
            drive = root_abs[:2]
        elif root_abs.startswith("\\\\"):
            return None, "anchor_root_required"
        if not drive:
            return None, "anchor_root_required"
        if drive.upper() == "C:":
            return None, "anchor_root_forbidden"
        anchor_parent = os.path.join(drive + "\\", ".tela-path-aliases")
    if _is_forbidden_alias_root(anchor_parent):
        return None, "anchor_root_forbidden"
    if not _is_ascii_text(anchor_parent):
        return None, "anchor_root_not_ascii"
    return anchor_parent, None


def _copy_atomic(source: str, dest: str, ops: PathOps) -> None:
    directory = os.path.dirname(dest)
    temp_name = f".tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}-{os.path.basename(dest)}"
    temp_path = os.path.join(directory, temp_name)
    if not _is_ascii_text(temp_path):
        raise OSError("temporary alias path is not ASCII")
    try:
        ops.copy_file(source, temp_path)
        ops.replace(temp_path, dest)
    finally:
        if ops.lexists(temp_path):
            try:
                ops.unlink(temp_path)
            except OSError:
                pass


def to_ascii_path_info(
    path: str | os.PathLike[str],
    *,
    is_dir: bool | None = None,
    alias_root: str | os.PathLike[str] | None = None,
    data_root: str | os.PathLike[str] | None = None,
    anchor_root: str | os.PathLike[str] | None = None,
    create_missing: bool = False,
    max_copy_bytes: int = MAX_COPY_BYTES,
    ops: PathOps | None = None,
) -> AliasResult:
    """Ensure an ASCII path on Windows and return the structured outcome.

    On POSIX this is a pure no-op and returns the input text unchanged.  On
    Windows ASCII inputs are returned unchanged too.  Non-ASCII paths are
    aliased inside ``alias_root`` (default ``<data_root>/cache/path-aliases``,
    or ``TELA_PATH_ALIAS_ROOT`` / ``TELA_DATA_ROOT`` env fallbacks).  Failure
    returns the original path with ``kind="fallback"`` and a ``reason``.
    """
    ops = ops or PathOps()
    raw = os.fspath(path)
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    source = str(raw)
    if not ops.is_windows():
        return AliasResult(source=source, path=source, kind="noop", aliased=False)
    if not _needs_alias(source):
        return AliasResult(source=source, path=source, kind="noop", aliased=False)
    if not source.strip():
        return _fallback(source, "empty_path")

    source_abs = ops.abspath(source)
    exists = ops.exists(source_abs)
    kind_dir = is_dir
    if kind_dir is None:
        if exists:
            kind_dir = ops.is_dir(source_abs)
        else:
            kind_dir = source.endswith(("/", "\\")) or Path(source_abs).suffix == ""

    if exists:
        if kind_dir and not ops.is_dir(source_abs):
            return _fallback(source, "source_not_dir", source_abs)
        if not kind_dir and ops.is_dir(source_abs):
            return _fallback(source, "source_not_file", source_abs)
    elif kind_dir and create_missing:
        try:
            ops.mkdirs(source_abs)
        except OSError:
            return _fallback(source, "source_missing", source_abs)
        exists = True
    else:
        return _fallback(source, "source_missing", source_abs)

    root_abs, reason = _resolve_alias_root(alias_root, data_root, ops)
    if reason:
        return _fallback(source, reason, source_abs)
    assert root_abs is not None
    ascii_root, reason = _prepare_alias_root(root_abs, anchor_root, ops)
    if reason:
        return _fallback(source, reason, source_abs)
    assert ascii_root is not None
    digest = _path_digest(source_abs, ops)

    if kind_dir:
        try:
            if not _ensure_safe_dir(Path(ascii_root) / ALIAS_DIRS_SUBDIR, Path(ascii_root), ops):
                return _fallback(source, "path_escape", source_abs)
        except OSError:
            return _fallback(source, "alias_root_unwritable", source_abs)
        dest = os.path.join(ascii_root, ALIAS_DIRS_SUBDIR, digest)
        if not _is_ascii_text(dest):
            return _fallback(source, "alias_not_ascii", source_abs)
        if ops.lexists(dest):
            if ops.is_reparse_point(dest) and ops.same_target(dest, source_abs):
                return AliasResult(
                    source=source,
                    path=dest,
                    kind="dir-junction",
                    aliased=True,
                    reused=True,
                    source_abspath=source_abs,
                )
            return _fallback(source, "alias_conflict", source_abs)
        try:
            ops.create_junction(source_abs, dest)
        except OSError as exc:
            return _fallback(source, f"junction_failed:{exc.__class__.__name__}", source_abs)
        return AliasResult(
            source=source,
            path=dest,
            kind="dir-junction",
            aliased=True,
            source_abspath=source_abs,
        )

    dest_dir = os.path.join(ascii_root, ALIAS_FILES_SUBDIR, digest)
    try:
        if not _ensure_safe_dir(Path(dest_dir), Path(ascii_root), ops):
            return _fallback(source, "path_escape", source_abs)
    except OSError:
        return _fallback(source, "alias_root_unwritable", source_abs)
    basename = os.path.basename(source_abs.rstrip("/\\"))
    safe_name = _ascii_safe_name(basename, key=source_abs, hash_len=DEFAULT_HASH_LEN)
    dest = os.path.join(dest_dir, safe_name)
    if not _is_ascii_text(dest):
        return _fallback(source, "alias_not_ascii", source_abs)

    if ops.lexists(dest):
        if ops.is_reparse_point(dest) or ops.is_dir(dest):
            return _fallback(source, "alias_conflict", source_abs)
        if ops.same_file(dest, source_abs):
            return AliasResult(
                source=source,
                path=dest,
                kind="file-hardlink",
                aliased=True,
                reused=True,
                source_abspath=source_abs,
            )
        try:
            same_copy = (
                ops.file_size(dest) == ops.file_size(source_abs)
                and ops.mtime_ns(dest) == ops.mtime_ns(source_abs)
            )
            source_size = ops.file_size(source_abs)
        except OSError:
            return _fallback(source, "alias_stat_failed", source_abs)
        if same_copy:
            return AliasResult(
                source=source,
                path=dest,
                kind="file-copy",
                aliased=True,
                reused=True,
                source_abspath=source_abs,
            )
        if source_size > max_copy_bytes:
            return _fallback(source, "copy_too_large", source_abs)
        try:
            _copy_atomic(source_abs, dest, ops)
        except OSError as exc:
            return _fallback(source, f"copy_failed:{exc.__class__.__name__}", source_abs)
        return AliasResult(
            source=source,
            path=dest,
            kind="file-copy",
            aliased=True,
            source_abspath=source_abs,
        )

    try:
        ops.create_hardlink(source_abs, dest)
        return AliasResult(
            source=source,
            path=dest,
            kind="file-hardlink",
            aliased=True,
            source_abspath=source_abs,
        )
    except OSError:
        if ops.lexists(dest):
            if ops.is_reparse_point(dest) or ops.is_dir(dest):
                return _fallback(source, "alias_conflict", source_abs)
            if ops.same_file(dest, source_abs):
                return AliasResult(
                    source=source,
                    path=dest,
                    kind="file-hardlink",
                    aliased=True,
                    reused=True,
                    source_abspath=source_abs,
                )
    try:
        source_size = ops.file_size(source_abs)
    except OSError:
        return _fallback(source, "alias_stat_failed", source_abs)
    if source_size > max_copy_bytes:
        return _fallback(source, "hardlink_failed_copy_too_large", source_abs)
    try:
        _copy_atomic(source_abs, dest, ops)
    except OSError as exc:
        return _fallback(source, f"copy_failed:{exc.__class__.__name__}", source_abs)
    return AliasResult(
        source=source,
        path=dest,
        kind="file-copy",
        aliased=True,
        source_abspath=source_abs,
    )


def to_ascii_path(
    path: str | os.PathLike[str],
    *,
    is_dir: bool | None = None,
    alias_root: str | os.PathLike[str] | None = None,
    data_root: str | os.PathLike[str] | None = None,
    anchor_root: str | os.PathLike[str] | None = None,
    create_missing: bool = False,
    max_copy_bytes: int = MAX_COPY_BYTES,
    ops: PathOps | None = None,
) -> str:
    """Return an ASCII-safe path (POSIX no-op) for Windows tela/ffmpeg runs.

    The original file/directory is never modified.  If aliasing fails the
    original path is returned; use :func:`to_ascii_path_info` to inspect the
    structured ``reason``.
    """
    return to_ascii_path_info(
        path,
        is_dir=is_dir,
        alias_root=alias_root,
        data_root=data_root,
        anchor_root=anchor_root,
        create_missing=create_missing,
        max_copy_bytes=max_copy_bytes,
        ops=ops,
    ).path


@dataclass(frozen=True)
class CleanupReport:
    alias_root: str
    removed_links: int = 0
    removed_hardlinks: int = 0
    removed_copies: int = 0
    removed_dirs: int = 0
    kept_files: int = 0
    errors: tuple[str, ...] = ()
    refused: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "alias_root": self.alias_root,
            "removed_links": self.removed_links,
            "removed_hardlinks": self.removed_hardlinks,
            "removed_copies": self.removed_copies,
            "removed_dirs": self.removed_dirs,
            "kept_files": self.kept_files,
            "errors": list(self.errors),
            "refused": self.refused,
        }


@dataclass(frozen=True)
class AnchorCleanupReport:
    """Outcome of :func:`cleanup_anchor` for one non-ASCII alias root."""

    alias_root: str
    anchor: str | None = None
    removed: bool = False
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "alias_root": self.alias_root,
            "anchor": self.anchor,
            "removed": self.removed,
            "reason": self.reason,
        }


def cleanup_anchor(
    alias_root: str | os.PathLike[str],
    *,
    anchor_root: str | os.PathLike[str] | None = None,
    ops: PathOps | None = None,
) -> AnchorCleanupReport:
    """Remove the ASCII anchor junction created for a non-ASCII *alias_root*.

    Only the exact deterministic ``root-<digest>`` reparse point that
    :func:`_prepare_alias_root` creates is removed (never traversed).  The
    physical alias root and any other anchors in the shared anchor directory
    are left alone.  POSIX is a no-op; a real directory/file at the anchor
    path is never deleted (``reason="anchor_not_reparse"``).
    """
    ops = ops or PathOps()
    raw = os.fspath(alias_root)
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    root_abs = ops.abspath(str(raw))
    if not ops.is_windows():
        return AnchorCleanupReport(
            alias_root=root_abs, reason="posix_noop"
        )
    if _is_ascii_text(root_abs):
        return AnchorCleanupReport(
            alias_root=root_abs, reason="alias_root_ascii"
        )
    anchor_parent, reason = _resolve_anchor_parent(root_abs, anchor_root, ops)
    if reason is not None:
        return AnchorCleanupReport(alias_root=root_abs, reason=reason)
    assert anchor_parent is not None
    anchor = os.path.join(anchor_parent, f"root-{_path_digest(root_abs, ops)}")
    if not ops.lexists(anchor):
        return AnchorCleanupReport(alias_root=root_abs, anchor=anchor, reason="anchor_missing")
    if not ops.is_reparse_point(anchor):
        return AnchorCleanupReport(
            alias_root=root_abs, anchor=anchor, reason="anchor_not_reparse"
        )
    if not ops.same_target(anchor, root_abs):
        return AnchorCleanupReport(
            alias_root=root_abs, anchor=anchor, reason="anchor_target_mismatch"
        )
    try:
        st = ops.lstat(anchor)
        if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
            ops.rmdir(anchor)
        else:
            ops.unlink(anchor)
    except OSError as exc:
        return AnchorCleanupReport(
            alias_root=root_abs,
            anchor=anchor,
            reason=f"remove_failed:{exc.__class__.__name__}",
        )
    return AnchorCleanupReport(alias_root=root_abs, anchor=anchor, removed=True)


def _in_files_tree(path: str, root: str) -> bool:
    rel = os.path.relpath(path, root).replace("\\", "/")
    return rel == ALIAS_FILES_SUBDIR or rel.startswith(ALIAS_FILES_SUBDIR + "/")


def cleanup_aliases(
    alias_root: str | os.PathLike[str],
    *,
    ops: PathOps | None = None,
    include_copies: bool = False,
) -> CleanupReport:
    """Remove alias links inside *alias_root* without touching real files.

    Removes symlinks/reparse points (never traversing them) and regular files
    with ``st_nlink > 1`` (hard links).  Single-link regular files are kept by
    default — this includes copied aliases on exFAT/FAT — so a real file is
    never deleted by mistake.  ``include_copies=True`` additionally deletes
    single-link regular files under ``<alias_root>/files/`` (the copy cache).
    Empty subdirectories are removed; *alias_root* itself is kept.
    """
    ops = ops or PathOps()
    root = os.fspath(alias_root)
    if isinstance(root, bytes):
        root = os.fsdecode(root)
    root_abs = ops.abspath(str(root))
    removed_links = removed_hardlinks = removed_copies = removed_dirs = kept_files = 0
    errors: list[str] = []
    if not ops.lexists(root_abs):
        return CleanupReport(alias_root=root_abs, refused="alias_root_missing")
    if ops.is_reparse_point(root_abs):
        return CleanupReport(alias_root=root_abs, refused="unsafe_alias_root_symlink")
    if not ops.is_dir(root_abs):
        return CleanupReport(alias_root=root_abs, refused="alias_root_not_dir")

    dirs: list[str] = []
    stack = [root_abs]
    while stack:
        current = stack.pop()
        try:
            entries = ops.scandir(current)
        except OSError as exc:
            errors.append(f"scandir:{current}:{exc.__class__.__name__}")
            continue
        for entry in entries:
            path = entry.path
            try:
                st = ops.lstat(path)
            except OSError as exc:
                errors.append(f"lstat:{path}:{exc.__class__.__name__}")
                continue
            try:
                if ops.is_reparse_point(path) or stat.S_ISLNK(st.st_mode):
                    if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                        ops.rmdir(path)
                    else:
                        ops.unlink(path)
                    removed_links += 1
                    continue
                if stat.S_ISDIR(st.st_mode):
                    dirs.append(path)
                    stack.append(path)
                    continue
                if stat.S_ISREG(st.st_mode):
                    if st.st_nlink > 1:
                        ops.unlink(path)
                        removed_hardlinks += 1
                    elif include_copies and _in_files_tree(path, root_abs):
                        ops.unlink(path)
                        removed_copies += 1
                    else:
                        kept_files += 1
                    continue
                kept_files += 1
            except OSError as exc:
                errors.append(f"remove:{path}:{exc.__class__.__name__}")

    for directory in sorted(dirs, key=lambda item: item.count(os.sep), reverse=True):
        try:
            ops.rmdir(directory)
            removed_dirs += 1
        except OSError:
            pass

    return CleanupReport(
        alias_root=root_abs,
        removed_links=removed_links,
        removed_hardlinks=removed_hardlinks,
        removed_copies=removed_copies,
        removed_dirs=removed_dirs,
        kept_files=kept_files,
        errors=tuple(errors),
    )


_LORA_MODE_RE = re.compile(r":(fold|branch|ref)$")
_LORA_STRENGTH_RE = re.compile(r":(\d+(?:\.\d+)?)$")


def _split_lora_suffix(value: str) -> tuple[str, str]:
    suffix = ""
    rest = value
    mode_match = _LORA_MODE_RE.search(rest)
    if mode_match:
        suffix = rest[mode_match.start() :] + suffix
        rest = rest[: mode_match.start()]
    strength_match = _LORA_STRENGTH_RE.search(rest)
    if strength_match:
        start = strength_match.start()
        # Do not treat a drive-relative path such as "D:12" as a strength suffix.
        if not (start == 1 and rest[0].isascii() and rest[0].isalpha()):
            suffix = rest[start:] + suffix
            rest = rest[:start]
    return rest, suffix


def ascii_lora_arg(
    path: str | os.PathLike[str],
    *,
    alias_root: str | os.PathLike[str] | None = None,
    data_root: str | os.PathLike[str] | None = None,
    anchor_root: str | os.PathLike[str] | None = None,
    ops: PathOps | None = None,
) -> str:
    """Return an absolute ASCII path for a ``--lora`` argument.

    tela 0.5.18+ treats LoRA names containing ``/`` as relative paths, so
    callers should pass an absolute path (and an ASCII alias when the path has
    non-ASCII components).  Optional ``:<strength>[:fold|branch|ref]`` colon
    suffixes are split off before aliasing and re-appended untouched.
    On POSIX the path is made absolute but otherwise left unchanged.
    """
    ops = ops or PathOps()
    raw = os.fspath(path)
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("lora path must be a non-empty string")
    path_part, suffix = _split_lora_suffix(raw)
    if not path_part:
        raise ValueError("lora path is empty")
    if not ops.is_windows():
        return ops.abspath(path_part) + suffix
    info = to_ascii_path_info(
        path_part,
        is_dir=False,
        alias_root=alias_root,
        data_root=data_root,
        anchor_root=anchor_root,
        ops=ops,
    )
    final = info.path
    if not os.path.isabs(final):
        final = ops.abspath(final)
    return final + suffix


@dataclass(frozen=True)
class PreparedTelaPaths:
    """Result of :func:`prepare_tela_paths`: env mapping plus semantic paths."""

    env: dict[str, str]
    paths: dict[str, str]
    results: tuple[AliasResult, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "env": dict(self.env),
            "paths": dict(self.paths),
            "results": [result.to_dict() for result in self.results],
        }

    def __iter__(self):
        # Convenience: ``env, paths = prepare_tela_paths(...)``.
        yield self.env
        yield self.paths

    def __getitem__(self, key: str) -> Any:
        if key in ("env", "paths", "results"):
            return getattr(self, key)
        raise KeyError(key)


def _coerce_path_entry(value: Any) -> tuple[Any, bool | None]:
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[1], bool):
        return value[0], value[1]
    return value, None


def _guess_is_dir_key(key: str, value: Any) -> bool:
    if key in TELA_PATH_ENV_DIRS:
        return True
    if key in TELA_PATH_ENV_FILES:
        return False
    upper = key.upper()
    if upper.endswith(("_DIR", "_HOME", "_CACHE", "_ROOT")):
        return True
    if upper.endswith(("_FILE", "_PRESET", "_PROFILE")):
        return False
    try:
        return Path(os.fspath(value)).suffix == ""
    except TypeError:
        return True


def _convert_env_paths(
    base: Mapping[str, Any],
    *,
    paths: Mapping[str, Any] | None,
    data_root: str | os.PathLike[str] | None,
    alias_root: str | os.PathLike[str] | None,
    anchor_root: str | os.PathLike[str] | None,
    create_missing: bool,
    ops: PathOps,
) -> tuple[dict[str, str], list[AliasResult]]:
    env: dict[str, str] = {}
    for key, value in base.items():
        env[str(key)] = value if isinstance(value, str) else os.fspath(value) if isinstance(value, os.PathLike) else str(value)
    results: list[AliasResult] = []
    for key in TELA_PATH_ENV_DIRS:
        value = env.get(key)
        if value is None or value == "":
            continue
        info = to_ascii_path_info(
            value,
            is_dir=True,
            alias_root=alias_root,
            data_root=data_root,
            anchor_root=anchor_root,
            create_missing=create_missing,
            ops=ops,
        )
        results.append(info)
        env[key] = info.path
    for key in TELA_PATH_ENV_FILES:
        value = env.get(key)
        if value is None or value == "":
            continue
        info = to_ascii_path_info(
            value,
            is_dir=False,
            alias_root=alias_root,
            data_root=data_root,
            anchor_root=anchor_root,
            create_missing=False,
            ops=ops,
        )
        results.append(info)
        env[key] = info.path
    if paths:
        for raw_key, raw_value in paths.items():
            key = str(raw_key)
            value, is_dir = _coerce_path_entry(raw_value)
            if value is None:
                continue
            if isinstance(value, str) and not value:
                continue
            if is_dir is None:
                is_dir = _guess_is_dir_key(key, value)
            info = to_ascii_path_info(
                value,
                is_dir=is_dir,
                alias_root=alias_root,
                data_root=data_root,
                anchor_root=anchor_root,
                create_missing=create_missing if is_dir else False,
                ops=ops,
            )
            results.append(info)
            env[key] = info.path
    return env, results


def build_ascii_env(
    env: Mapping[str, Any] | None = None,
    paths: Mapping[str, Any] | None = None,
    *,
    data_root: str | os.PathLike[str] | None = None,
    alias_root: str | os.PathLike[str] | None = None,
    anchor_root: str | os.PathLike[str] | None = None,
    create_missing: bool = False,
    ops: PathOps | None = None,
) -> dict[str, str]:
    """Return an env mapping with tela path variables routed through aliases.

    * ``env`` is copied; unrelated keys are preserved byte-for-byte.  When
      ``env`` is ``None`` a copy of ``os.environ`` is used (same as
      ``guards.build_env``), never printed or logged.
    * Known path keys (``TELA_CACHE``, ``TEMP``, ``TMP``, models/cache/output
      dirs, preset/converted files) are converted with :func:`to_ascii_path`.
    * ``paths`` lets callers add/convert extra path entries (``models_dir``,
      ``cache_dir``, ``preset`` ...); a value may be a path or ``(path,
      is_dir)``.
    * POSIX is a no-op for path contents; missing Windows aliases fall back to
      the original path.
    """
    ops = ops or PathOps()
    base: Mapping[str, Any] = os.environ if env is None else env
    converted, _ = _convert_env_paths(
        base,
        paths=paths,
        data_root=data_root,
        alias_root=alias_root,
        anchor_root=anchor_root,
        create_missing=create_missing,
        ops=ops,
    )
    return converted


def prepare_tela_paths(
    *,
    data_root: str | os.PathLike[str] | None = None,
    models_dir: str | os.PathLike[str] | None = None,
    cache_dir: str | os.PathLike[str] | None = None,
    output_dir: str | os.PathLike[str] | None = None,
    temp_dir: str | os.PathLike[str] | None = None,
    preset: str | os.PathLike[str] | None = None,
    converted_dir: str | os.PathLike[str] | None = None,
    env: Mapping[str, Any] | None = None,
    alias_root: str | os.PathLike[str] | None = None,
    anchor_root: str | os.PathLike[str] | None = None,
    create_missing: bool = False,
    ops: PathOps | None = None,
) -> PreparedTelaPaths:
    """Alias the semantic tela paths and return both env and path mappings.

    ``models_dir``, ``cache_dir``, ``output_dir`` and ``temp_dir`` are
    directories; ``preset`` is a file; ``converted_dir`` is a directory.
    They are also mapped to ``TELA_MODELS``, ``TELA_CACHE``,
    ``TELA_OUTPUT_DIR``, ``TEMP``/``TMP``/``TMPDIR``, ``TELA_PRESET`` and
    ``TELA_CONVERTED_DIR``.  Unrelated ``env`` entries are preserved.
    """
    ops = ops or PathOps()
    base: dict[str, Any] = dict(os.environ if env is None else env)
    semantic: tuple[tuple[str, Any, bool], ...] = (
        ("models_dir", models_dir, True),
        ("cache_dir", cache_dir, True),
        ("output_dir", output_dir, True),
        ("temp_dir", temp_dir, True),
        ("preset", preset, False),
        ("converted_dir", converted_dir, True),
    )
    results: list[AliasResult] = []
    paths: dict[str, str] = {}
    for key, value, is_dir in semantic:
        if value is None:
            continue
        info = to_ascii_path_info(
            value,
            is_dir=is_dir,
            alias_root=alias_root,
            data_root=data_root,
            anchor_root=anchor_root,
            create_missing=create_missing if is_dir else False,
            ops=ops,
        )
        results.append(info)
        paths[key] = info.path

    env_targets = {
        "models_dir": ("TELA_MODELS",),
        "cache_dir": ("TELA_CACHE",),
        "output_dir": ("TELA_OUTPUT_DIR",),
        "temp_dir": ("TEMP", "TMP", "TMPDIR"),
        "preset": ("TELA_PRESET",),
        "converted_dir": ("TELA_CONVERTED_DIR",),
    }
    for key, env_keys in env_targets.items():
        if key in paths:
            for env_key in env_keys:
                base[env_key] = paths[key]

    env_result, env_infos = _convert_env_paths(
        base,
        paths=None,
        data_root=data_root,
        alias_root=alias_root,
        anchor_root=anchor_root,
        create_missing=create_missing,
        ops=ops,
    )
    results.extend(env_infos)
    return PreparedTelaPaths(env=env_result, paths=paths, results=tuple(results))


def _detect_1113(text: Any) -> bool:
    if text is None:
        return False
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    value = str(text)
    if "no mapping for the unicode" in value.lower():
        return True
    return re.search(r"(?<!\d)1113(?!\d)", value) is not None


def is_codepage_error(text: Any) -> bool:
    """True when ``text`` contains Windows error 1113 or its Unicode message."""

    return _detect_1113(text)


def _collect_non_ascii_args(args: Sequence[Any] | None) -> list[dict[str, Any]]:
    if not args:
        return []
    values: list[str] = []
    for item in args:
        if isinstance(item, (str, os.PathLike)):
            values.append(os.fspath(item) if isinstance(item, str) else os.fsdecode(os.fspath(item)))
        else:
            values.append(str(item))
    found: list[dict[str, Any]] = []
    previous_flag: str | None = None
    expect_value = False
    for index, value in enumerate(values):
        if (
            expect_value
            and previous_flag is not None
            and previous_flag.lower() in _SENSITIVE_ARG_FLAGS
        ):
            # Always consume the next item as the sensitive flag's value so a
            # value like ``--示例`` cannot be mistaken for a new flag or
            # bypass redaction (including ``--secret=value`` shaped values).
            if _needs_alias(value):
                found.append(
                    {"index": index, "flag": previous_flag, "value": "[redacted]"}
                )
            expect_value = False
            previous_flag = None
            continue
        if value.startswith("--"):
            if "=" in value:
                name = value.split("=", 1)[0]
                previous_flag = None
                expect_value = False
                if not _needs_alias(value):
                    continue
                display = (
                    f"{name}=[redacted]"
                    if name.lower() in _SENSITIVE_ARG_FLAGS
                    else value
                )
                found.append({"index": index, "flag": name, "value": display})
                continue
            previous_flag = value
            expect_value = True
            if _needs_alias(value):
                found.append({"index": index, "flag": value, "value": value})
            continue
        flag: str | None = None
        display = value
        if expect_value and previous_flag is not None:
            flag = previous_flag
            if flag.lower() in _SENSITIVE_ARG_FLAGS:
                display = "[redacted]"
        expect_value = False
        previous_flag = None
        if not _needs_alias(value):
            continue
        found.append({"index": index, "flag": flag, "value": display})
    return found


def codepage_diagnostics(
    text: Any = None,
    args: Sequence[Any] | None = None,
    *,
    ops: PathOps | None = None,
) -> dict[str, Any]:
    """Diagnose Windows codepage failures (``error 1113``).

    Non-Windows returns ``platform='posix'`` and ``noop=True`` without calling
    any Win32 API.  On Windows, reports build number and ACP/OEMCP (when
    available via kernel32), lists startup arguments containing non-ASCII
    characters (secret-looking values are redacted) and produces readable
    suggestions when the error text contains ``1113`` or
    ``No mapping for the Unicode``.  Never touches the network.
    """
    ops = ops or PathOps()
    detected = _detect_1113(text)
    non_ascii_args = _collect_non_ascii_args(args)
    if not ops.is_windows():
        return {
            "platform": "posix",
            "noop": True,
            "windows_build": None,
            "acp": None,
            "oemcp": None,
            "utf8_codepage_active": None,
            "error_1113_detected": detected,
            "non_ascii_args": non_ascii_args,
            "messages": [],
        }

    build = ops.windows_build_number()
    acp = ops.get_acp()
    oemcp = ops.get_oemcp()
    utf8_active = (acp == 65001) if acp is not None else None
    messages: list[str] = []
    if detected:
        messages.append(
            "偵測到 error 1113 或「No mapping for the Unicode character」：tela 以系統本地代碼頁開啟含非 ASCII 的路徑而失敗。"
        )
        messages.append(
            "建議用 to_ascii_path / build_ascii_env / prepare_tela_paths 將 models、cache、TEMP、TMP、preset 與輸入輸出路徑轉成 ASCII 別名後再啟動 tela。"
        )
    if build is not None and build < 18362:
        messages.append(
            f"Windows 組建 {build} 低於 1903 (18362)，代碼頁支援過舊；請更新 Windows 或改用 ASCII 別名。"
        )
    if acp is not None and acp != 65001:
        messages.append(
            f"系統 ACP={acp} 不是 65001 (UTF-8)；可啟用「使用 Unicode UTF-8 提供全球語言支援」(Beta)，或依賴 ASCII 別名（建議）。"
        )
    elif acp == 65001 and detected:
        messages.append(
            "系統 ACP=65001 (UTF-8 已啟用)；若仍出現 1113，請檢查子程序是否繼承 UTF-8 設定，並使用 ASCII 別名。"
        )
    if non_ascii_args:
        indices = ", ".join(str(item["index"]) for item in non_ascii_args)
        messages.append(
            f"啟動參數有 {len(non_ascii_args)} 項含非 ASCII 字元（索引：{indices}）；請先轉成 ASCII 別名或改用 ASCII 路徑。"
        )
    if not messages and text:
        messages.append("未在錯誤文字中發現 1113 或非 ASCII 參數；若仍失敗，請附上完整日誌與啟動參數。")
    return {
        "platform": "windows",
        "noop": False,
        "windows_build": build,
        "acp": acp,
        "oemcp": oemcp,
        "utf8_codepage_active": utf8_active,
        "error_1113_detected": detected,
        "non_ascii_args": non_ascii_args,
        "messages": messages,
    }
