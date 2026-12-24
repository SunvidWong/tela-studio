"""Tela engine capability probe: scan the binary and runtime DLLs for features.

Version-agnostic, dependency-free capability evidence for tela ``0.5.20`` /
``0.5.25``. Instead of trusting a version string, the probe streams the tela
executable (plus tela companion libraries and an injected ``reader``) and looks
for a small, curated set of ASCII marker strings. Every candidate comes from
our own probe/report facts (``docs/TELA_RULES_CAPS_PARAMS.md`` and
``REPORT.md`` P1-3/P1-4/P1-5/P2-8); see ``docs/TELA_RULES_CAPS_PARAMS.md`` for
the source of each marker and the Windows real-binary verification checklist.

Design notes:

* No GPU, no subprocess execution and no network: only bounded byte reads.
* Reads are chunked with an overlap window so markers split across chunk
  boundaries still match; total scanned bytes are capped (default 512 MiB) so a
  huge or malformed file cannot exhaust memory.
* Cache key is ``(real_path, mtime_ns, size, scheme_version)``. Pass a
  ``MutableMapping`` for an in-memory cache or a path for a JSON cache file
  under ``data_root`` (never default to ``C:``). Only complete scans are
  cached; failures and truncated scans are re-probed.
* Feature states are ``True`` / ``False`` / ``"unknown"`` (``UNKNOWN``). A
  feature is only ``False`` when every scan target was read completely and the
  marker was absent; errors, truncation or unreadable companions yield
  ``"unknown"`` for unmatched features.
* :func:`to_capability_hints` returns plain dicts with Tri-compatible strings
  (``"yes"``/``"no"``/``"unknown"``) so a later integration can merge the
  result into ``CapabilityReport`` without importing any unmerged module.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import stat as stat_module
import time
from collections.abc import Callable, Iterable, Mapping, MutableMapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

SCHEME_VERSION = 1
UNKNOWN = "unknown"
DEFAULT_CHUNK_SIZE = 1 << 20  # 1 MiB
DEFAULT_MAX_SCAN_BYTES = 512 * 1024 * 1024  # 512 MiB total across scan targets

# reader(path, offset, size) -> bytes (may return fewer bytes; b"" means EOF)
Reader = Callable[[Path, int, int], bytes]


def default_reader(path: Path, offset: int, size: int) -> bytes:
    """Stream one bounded slice from ``path``."""
    with Path(path).open("rb") as handle:
        handle.seek(offset)
        return handle.read(size)


# ---------------------------------------------------------------------------
# Candidate features (curated from our own probe/report facts)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FeatureSpec:
    """A binary capability marker and where its candidate strings come from."""

    name: str
    needles: tuple[bytes, ...]
    summary: str = ""
    source: str = ""
    case_insensitive: bool = False


DEFAULT_FEATURES: tuple[FeatureSpec, ...] = (
    FeatureSpec(
        name="allow_local_paths",
        needles=(b"allow-local-paths",),
        summary="serve /v1 accepts local filesystem paths (loopback only)",
        source="REPORT.md P1-5/P2-8 candidate (not in 0.5.20 --help flag list; verify on real binary)",
    ),
    FeatureSpec(
        name="spark_reblock_reuse",
        needles=(b"spark-reblock-reuse",),
        summary="0.5.20 block reuse flag",
        source="docs/TELA_RULES_CAPS_PARAMS.md §2 CLI flags (--spark-reblock-reuse)",
    ),
    FeatureSpec(
        name="upscaler",
        needles=(b"--upscaler",),
        summary="pixel upscaler option",
        source="docs/TELA_RULES_CAPS_PARAMS.md §2 CLI flags (--upscaler)",
    ),
    FeatureSpec(
        name="latent_upscaler",
        needles=(b"latent-upscaler", b"latent_upscaler"),
        summary="latent second pass upscaler",
        source="REPORT.md P1-3/P1-4 candidate (verify on real binary)",
    ),
    FeatureSpec(
        name="controlnet",
        needles=(b"--controlnet",),
        summary="ControlNet conditioning option",
        source="docs/TELA_RULES_CAPS_PARAMS.md §2 CLI flags (--controlnet)",
    ),
    FeatureSpec(
        name="dial",
        needles=(b"--dial",),
        summary="steering vector (dial) option",
        source="docs/TELA_RULES_CAPS_PARAMS.md §2 CLI flags (--dial)",
    ),
    FeatureSpec(
        name="extend",
        needles=(b"--extend",),
        summary="video continuation/extend option",
        source="REPORT.md P2-8 candidate (extend tail frames 39+51k; verify on real binary)",
    ),
    FeatureSpec(
        name="dub",
        needles=(b"--dub",),
        summary="dub-only (audio-only) option",
        source="REPORT.md P2-8 candidate (dub= option; verify on real binary)",
    ),
    FeatureSpec(
        name="guidance",
        needles=(b"--guidance", b"guidance stages"),
        summary="guidance stages option",
        source="REPORT.md P1-3/P1-4 candidate (guidance/SLG; verify on real binary)",
    ),
    FeatureSpec(
        name="spectral",
        needles=(b"--spectral", b"spectral is incompatible", b"spectral: is incompatible"),
        summary="Spectral acceleration option",
        source="REPORT.md P1-3/P1-4 candidate (Spectral on/speed; verify on real binary)",
    ),
    FeatureSpec(
        name="step_cache",
        needles=(b"liteca", b"step_cache", b"step-cache"),
        summary="LiteCa step cache option",
        source="REPORT.md P1-3 (LiteCa step cache) + docs/TELA_RULES_CAPS_PARAMS.md binary string scan style",
        case_insensitive=True,
    ),
    FeatureSpec(
        name="nvenc",
        needles=(b"h264_nvenc", b"hevc_nvenc"),
        summary="NVENC video encoding path",
        source="REPORT.md P1-3 (video_codec=nvenc) + probe binary string scan (ffmpeg encoder names)",
    ),
    FeatureSpec(
        name="allow_legacy_render",
        needles=(b"allow-legacy-render",),
        summary="legacy POST /render opt-in flag",
        source="docs/TELA_RULES_CAPS_PARAMS.md §2/§5.1/§5.2 (legacy /render disabled message)",
    ),
    FeatureSpec(
        name="windowed",
        needles=(b"--window-frames", b"--window-overlap"),
        summary="long-video windowing options",
        source="docs/TELA_RULES_CAPS_PARAMS.md §2 CLI flags (--window-frames/--window-overlap)",
    ),
    FeatureSpec(
        name="preview",
        needles=(b"--preview", b"preview-scale"),
        summary="sampling preview option",
        source="docs/TELA_RULES_CAPS_PARAMS.md §2 CLI flags (--preview/--preview-scale)",
    ),
    FeatureSpec(
        name="preload_codecs",
        needles=(b"--preload-codecs",),
        summary="preload codecs option",
        source="docs/TELA_RULES_CAPS_PARAMS.md §2 CLI flags (--preload-codecs)",
    ),
    FeatureSpec(
        name="v1_videos",
        needles=(b"/v1/videos",),
        summary="asynchronous /v1/videos job API",
        source="docs/TELA_RULES_CAPS_PARAMS.md §5.1/§5.2 HTTP routes + binary strings",
    ),
)

# Companion engine libraries that live next to tela.exe / tela on Windows/Linux.
# CUDA runtime DLLs are deliberately excluded from feature scanning (they are
# only used for CUDA version inference) to avoid false positives.
_COMPANION_PATTERNS: tuple[str, ...] = (
    "tela*.dll",
    "tela*.so",
    "tela*.so.*",
    "libtela*.so",
    "libtela*.so.*",
)


# ---------------------------------------------------------------------------
# Evidence models
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CudaRuntimeInfo:
    """CUDA runtime version inferred from sibling DLL/SO filenames."""

    cuda_version: str = UNKNOWN
    runtime_files: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    binary_dir: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "cuda_version": self.cuda_version,
            "runtime_files": list(self.runtime_files),
            "notes": list(self.notes),
            "binary_dir": self.binary_dir,
        }


@dataclass(frozen=True)
class CapabilityEvidence:
    """Result of :func:`probe_tela_capabilities`."""

    features: Mapping[str, bool | str] = field(default_factory=dict)
    evidence: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    cuda_version: str = UNKNOWN
    cuda_runtime_files: tuple[str, ...] = ()
    binary_path: str | None = None
    real_path: str | None = None
    mtime_ns: int | None = None
    size: int | None = None
    probed_at: float = 0.0
    scheme_version: int = SCHEME_VERSION
    files_scanned: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    error: str | None = None
    error_code: str | None = None
    cached: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None

    def feature_state(self, name: str) -> bool | None:
        """``True`` / ``False`` / ``None`` (unknown or absent)."""
        value = self.features.get(name, UNKNOWN)
        if value is True:
            return True
        if value is False:
            return False
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "features": dict(self.features),
            "evidence": {name: list(hits) for name, hits in self.evidence.items()},
            "cuda_version": self.cuda_version,
            "cuda_runtime_files": list(self.cuda_runtime_files),
            "binary_path": self.binary_path,
            "real_path": self.real_path,
            "mtime_ns": self.mtime_ns,
            "size": self.size,
            "probed_at": self.probed_at,
            "scheme_version": self.scheme_version,
            "files_scanned": list(self.files_scanned),
            "notes": list(self.notes),
            "error": self.error,
            "error_code": self.error_code,
            "cached": self.cached,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CapabilityEvidence:
        """Rebuild evidence from a cached dict (tolerant of missing keys)."""
        raw_features = data.get("features") if isinstance(data, Mapping) else None
        features: dict[str, bool | str] = {}
        if isinstance(raw_features, Mapping):
            for name, value in raw_features.items():
                if isinstance(value, bool):
                    features[str(name)] = value
                elif isinstance(value, str):
                    lowered = value.strip().lower()
                    if lowered in {"yes", "true", "on"}:
                        features[str(name)] = True
                    elif lowered in {"no", "false", "off"}:
                        features[str(name)] = False
                    else:
                        features[str(name)] = UNKNOWN
                else:
                    features[str(name)] = UNKNOWN
        raw_evidence = data.get("evidence")
        evidence: dict[str, tuple[str, ...]] = {}
        if isinstance(raw_evidence, Mapping):
            for name, hits in raw_evidence.items():
                if isinstance(hits, (list, tuple)):
                    evidence[str(name)] = tuple(str(hit) for hit in hits)
        raw_runtime = data.get("cuda_runtime_files")
        runtime_files = (
            tuple(str(item) for item in raw_runtime) if isinstance(raw_runtime, (list, tuple)) else ()
        )
        raw_files = data.get("files_scanned")
        files_scanned = tuple(str(item) for item in raw_files) if isinstance(raw_files, (list, tuple)) else ()
        raw_notes = data.get("notes")
        notes = tuple(str(item) for item in raw_notes) if isinstance(raw_notes, (list, tuple)) else ()
        cuda_version = data.get("cuda_version")
        if not isinstance(cuda_version, str) or not cuda_version:
            cuda_version = UNKNOWN
        mtime_ns = data.get("mtime_ns")
        size = data.get("size")
        scheme_version = data.get("scheme_version")
        probed_at = data.get("probed_at")
        return cls(
            features=features,
            evidence=evidence,
            cuda_version=cuda_version,
            cuda_runtime_files=runtime_files,
            binary_path=data.get("binary_path") if isinstance(data.get("binary_path"), str) else None,
            real_path=data.get("real_path") if isinstance(data.get("real_path"), str) else None,
            mtime_ns=int(mtime_ns) if isinstance(mtime_ns, int) else None,
            size=int(size) if isinstance(size, int) else None,
            probed_at=float(probed_at) if isinstance(probed_at, (int, float)) else 0.0,
            scheme_version=int(scheme_version) if isinstance(scheme_version, int) else SCHEME_VERSION,
            files_scanned=files_scanned,
            notes=notes,
            error=data.get("error") if isinstance(data.get("error"), str) else None,
            error_code=data.get("error_code") if isinstance(data.get("error_code"), str) else None,
            cached=False,
        )


# ---------------------------------------------------------------------------
# CUDA runtime inference from sibling DLL/SO names
# ---------------------------------------------------------------------------
_WIN_CUDART_RE = re.compile(r"^cudart64_(\d+)\.dll$", re.IGNORECASE)
_WIN_CUBLAS_RE = re.compile(r"^cublas(?:lt)?64_(\d+)\.dll$", re.IGNORECASE)
_WIN_CUDNN_RE = re.compile(r"^cudnn.*\.dll$", re.IGNORECASE)
_LINUX_CUDART_RE = re.compile(r"^libcudart\.so\.(\d+)(?:\.(\d+))?$", re.IGNORECASE)
_LINUX_CUBLAS_RE = re.compile(r"^libcublas(?:lt)?\.so\.(\d+)(?:\.(\d+))?$", re.IGNORECASE)
_LINUX_CUDNN_RE = re.compile(r"^libcudnn.*\.so(?:\.\d+)*$", re.IGNORECASE)


def inspect_tela_binary(tela_binary: str | os.PathLike[str]) -> CudaRuntimeInfo:
    """Infer the CUDA runtime major version from DLL/SO files next to the binary.

    Looks for ``cudart64_<major>.dll`` / ``cublas(lt)64_<major>.dll`` /
    ``cudnn*.dll`` on Windows-style installs and ``libcudart.so.<major>[.<minor>]``
    / ``libcublas(lt).so.<major>...`` / ``libcudnn*.so*`` on Linux-style
    installs. ``cudnn`` filenames encode the cuDNN version, not the CUDA
    version, so they are recorded as runtime files but never used to infer a
    CUDA major. Missing directory or no matching files yield ``"unknown"``
    without raising.
    """
    raw = Path(tela_binary)
    parent = raw.parent
    try:
        if not parent.exists() or not parent.is_dir():
            return CudaRuntimeInfo(
                cuda_version=UNKNOWN,
                notes=(f"binary directory not found: {parent}",),
                binary_dir=str(parent),
            )
    except OSError as exc:
        return CudaRuntimeInfo(
            cuda_version=UNKNOWN,
            notes=(f"cannot inspect binary directory {parent}: {exc}",),
            binary_dir=str(parent),
        )

    try:
        entries = list(parent.iterdir())
    except OSError as exc:
        return CudaRuntimeInfo(
            cuda_version=UNKNOWN,
            notes=(f"cannot list binary directory {parent}: {exc}",),
            binary_dir=str(parent),
        )

    cudart_majors: dict[int, list[str]] = {}
    cublas_majors: dict[int, list[str]] = {}
    cudnn_files: list[str] = []
    runtime_files: list[str] = []
    for entry in entries:
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        name = entry.name
        lowered = name.lower()
        match = _WIN_CUDART_RE.match(name) or _LINUX_CUDART_RE.match(name)
        if match:
            major = int(match.group(1))
            cudart_majors.setdefault(major, []).append(name)
            runtime_files.append(name)
            continue
        match = _WIN_CUBLAS_RE.match(name) or _LINUX_CUBLAS_RE.match(name)
        if match:
            major = int(match.group(1))
            cublas_majors.setdefault(major, []).append(name)
            runtime_files.append(name)
            continue
        if _WIN_CUDNN_RE.match(name) or _LINUX_CUDNN_RE.match(name) or lowered.startswith("libcudnn"):
            cudnn_files.append(name)
            runtime_files.append(name)

    notes: list[str] = []
    version = UNKNOWN
    chosen: dict[int, list[str]] | None = None
    source_label = ""
    if cudart_majors:
        chosen = cudart_majors
        source_label = "cudart"
    elif cublas_majors:
        chosen = cublas_majors
        source_label = "cublas"
        notes.append("CUDA major inferred from cublas filename because no cudart runtime file was found")
    if chosen is not None:
        majors = sorted(chosen)
        major = majors[-1]
        version = str(major)
        if len(majors) > 1:
            notes.append(
                f"multiple CUDA runtime majors found ({', '.join(str(item) for item in majors)}); picked {major}"
            )
        files_for_major = sorted(chosen[major])
        notes.append(f"CUDA major {major} inferred from {source_label} files: {', '.join(files_for_major)}")
    if cudnn_files:
        notes.append(
            f"cuDNN runtime files present but not used for CUDA major inference: {', '.join(sorted(cudnn_files))}"
        )
    if version == UNKNOWN and not notes:
        notes.append("no CUDA runtime DLL/SO files found next to the binary")
    return CudaRuntimeInfo(
        cuda_version=version,
        runtime_files=tuple(sorted(runtime_files)),
        notes=tuple(notes),
        binary_dir=str(parent),
    )


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------
def cache_key(
    real_path: str | os.PathLike[str],
    mtime_ns: int,
    size: int,
    scheme_version: int = SCHEME_VERSION,
) -> tuple[str, int, int, int]:
    """Cache key: ``(real_path, mtime_ns, size, scheme_version)``."""
    return (str(real_path), int(mtime_ns), int(size), int(scheme_version))


def default_cache_file(data_root: str | os.PathLike[str]) -> Path:
    """Suggested cache file location under the workbench ``data_root``."""
    return Path(data_root) / "cache" / "tela_caps_cache.json"


def _file_cache_key(key: tuple[str, int, int, int]) -> str:
    return json.dumps(list(key), ensure_ascii=False)


def _load_cache_file(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_cache_file(path: Path, entries: Mapping[str, Any]) -> None:
    tmp: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        with tmp.open("w", encoding="utf8") as handle:
            json.dump(entries, handle, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        # Cache persistence is best-effort; never fail the probe because of it.
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass


def _cache_lookup(cache: Any, key: tuple[str, int, int, int]) -> CapabilityEvidence | None:
    if cache is None:
        return None
    raw: Any = None
    if isinstance(cache, (str, os.PathLike)):
        entries = _load_cache_file(Path(cache))
        raw = entries.get(_file_cache_key(key))
    elif isinstance(cache, MutableMapping):
        raw = cache.get(key)
    if raw is None:
        return None
    if isinstance(raw, CapabilityEvidence):
        return replace(raw, cached=True)
    if isinstance(raw, Mapping):
        return replace(CapabilityEvidence.from_dict(raw), cached=True)
    return None


def _cache_store(cache: Any, key: tuple[str, int, int, int], evidence: CapabilityEvidence) -> None:
    if cache is None:
        return
    stored = replace(evidence, cached=False).to_dict()
    if isinstance(cache, (str, os.PathLike)):
        path = Path(cache)
        entries = _load_cache_file(path)
        entries[_file_cache_key(key)] = stored
        _save_cache_file(path, entries)
    elif isinstance(cache, MutableMapping):
        cache[key] = stored


# ---------------------------------------------------------------------------
# Binary scanning
# ---------------------------------------------------------------------------
def _discover_companions(binary: Path) -> list[Path]:
    parent = binary.parent
    try:
        entries = list(parent.iterdir())
        binary_real = os.path.realpath(binary)
    except OSError:
        return []
    found: list[Path] = []
    for entry in entries:
        try:
            if not entry.is_file():
                continue
            if os.path.realpath(entry) == binary_real:
                continue
        except OSError:
            continue
        lowered = entry.name.lower()
        if any(fnmatch.fnmatch(lowered, pattern) for pattern in _COMPANION_PATTERNS):
            found.append(entry)
    return sorted(found, key=lambda item: item.name.lower())


def _resolve_extra_files(binary: Path, extra_files: Iterable[str | os.PathLike[str]] | None) -> list[Path]:
    resolved: list[Path] = []
    for item in extra_files or ():
        if item is None:
            continue
        candidate = Path(item)
        if not candidate.is_absolute():
            candidate = binary.parent / candidate
        resolved.append(candidate)
    return resolved


def _dedupe_files(files: Sequence[Path]) -> list[Path]:
    seen: set[str] = set()
    result: list[Path] = []
    for path in files:
        try:
            key = os.path.realpath(path)
        except OSError:
            key = str(path)
        if key in seen:
            continue
        seen.add(key)
        result.append(path)
    return result


def _match_window(
    window: bytes,
    pending: dict[str, FeatureSpec],
    found: dict[str, list[str]],
    file_name: str,
) -> None:
    lower_window: bytes | None = None
    for name in list(pending):
        spec = pending[name]
        if spec.case_insensitive:
            if lower_window is None:
                lower_window = window.lower()
            haystack = lower_window
        else:
            haystack = window
        hits = [
            needle
            for needle in spec.needles
            if (needle.lower() if spec.case_insensitive else needle) in haystack
        ]
        if hits:
            for needle in hits:
                label = f"{file_name}:{needle.decode('ascii', 'replace')}"
                if label not in found[name]:
                    found[name].append(label)
            pending.pop(name, None)


@dataclass
class _ScanOutcome:
    found: dict[str, list[str]]
    scanned_files: list[str]
    scanned_bytes: int
    truncated: bool = False
    incomplete: bool = False
    error: str | None = None
    error_code: str | None = None
    notes: list[str] = field(default_factory=list)


def _scan_targets(
    files: Sequence[Path],
    specs: Sequence[FeatureSpec],
    reader: Reader,
    chunk_size: int,
    max_bytes: int,
) -> _ScanOutcome:
    outcome = _ScanOutcome(found={spec.name: [] for spec in specs}, scanned_files=[], scanned_bytes=0)
    pending: dict[str, FeatureSpec] = {spec.name: spec for spec in specs}
    max_needle_len = max((len(needle) for spec in specs for needle in spec.needles), default=1)
    overlap = max(0, max_needle_len - 1)
    if chunk_size <= 0:
        chunk_size = DEFAULT_CHUNK_SIZE
    if max_bytes < 0:
        max_bytes = 0

    for file_path in files:
        if not pending:
            break
        try:
            st = file_path.stat()
        except FileNotFoundError:
            outcome.notes.append(f"scan target missing: {file_path}")
            outcome.incomplete = True
            continue
        except OSError as exc:
            outcome.notes.append(f"scan target unreadable: {file_path}: {exc}")
            outcome.incomplete = True
            continue
        if not stat_module.S_ISREG(st.st_mode):
            outcome.notes.append(f"scan target is not a regular file: {file_path}")
            outcome.incomplete = True
            continue
        file_size = int(st.st_size)
        if file_size <= 0:
            outcome.notes.append(f"scan target empty: {file_path}")
            outcome.incomplete = True
            continue
        remaining_budget = max_bytes - outcome.scanned_bytes
        if remaining_budget <= 0:
            outcome.truncated = True
            outcome.notes.append(f"scan byte budget exhausted before reading {file_path.name}")
            break
        to_read = min(file_size, remaining_budget)
        if to_read < file_size:
            outcome.truncated = True
            outcome.notes.append(
                f"scan byte budget truncates {file_path.name} at {to_read}/{file_size} bytes"
            )
        outcome.scanned_files.append(str(file_path))
        offset = 0
        tail = b""
        file_bytes = 0
        while offset < to_read and pending:
            want = min(chunk_size, to_read - offset)
            try:
                chunk = reader(file_path, offset, want)
            except PermissionError as exc:
                outcome.error = f"cannot read {file_path}: {exc}"
                outcome.error_code = "permission_denied"
                break
            except OSError as exc:
                outcome.error = f"cannot read {file_path}: {exc}"
                outcome.error_code = "read_error"
                break
            if not isinstance(chunk, (bytes, bytearray)):
                outcome.error = f"reader returned non-bytes for {file_path}"
                outcome.error_code = "read_error"
                break
            chunk_bytes = bytes(chunk[:want])
            if not chunk_bytes:
                break
            file_bytes += len(chunk_bytes)
            window = tail + chunk_bytes
            _match_window(window, pending, outcome.found, file_path.name)
            if pending and overlap:
                tail = window[-overlap:]
            else:
                tail = b""
            offset += len(chunk_bytes)
        outcome.scanned_bytes += file_bytes
        if outcome.error is not None:
            break
        if to_read == file_size and offset < file_size:
            outcome.notes.append(f"short read for {file_path.name}: {offset}/{file_size} bytes")
            outcome.incomplete = True
    return outcome


def _error_evidence(
    binary_path: str,
    *,
    code: str,
    message: str,
    specs: Sequence[FeatureSpec],
    notes: Sequence[str] = (),
    real_path: str | None = None,
    mtime_ns: int | None = None,
    size: int | None = None,
) -> CapabilityEvidence:
    features: dict[str, bool | str] = {spec.name: UNKNOWN for spec in specs}
    evidence: dict[str, tuple[str, ...]] = {spec.name: () for spec in specs}
    return CapabilityEvidence(
        features=features,
        evidence=evidence,
        binary_path=binary_path,
        real_path=real_path,
        mtime_ns=mtime_ns,
        size=size,
        probed_at=time.time(),
        scheme_version=SCHEME_VERSION,
        notes=tuple(notes),
        error=message,
        error_code=code,
        cached=False,
    )


def probe_tela_capabilities(
    tela_binary: str | os.PathLike[str],
    *,
    extra_files: Iterable[str | os.PathLike[str]] | None = None,
    cache: MutableMapping[Any, Any] | str | os.PathLike[str] | None = None,
    reader: Reader | None = None,
    specs: Sequence[FeatureSpec] | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    max_bytes: int = DEFAULT_MAX_SCAN_BYTES,
) -> CapabilityEvidence:
    """Probe a tela binary (and siblings) for feature markers.

    Returns :class:`CapabilityEvidence`. Missing/unreadable/empty/directory
    inputs return structured evidence with ``error_code`` and all features
    ``"unknown"`` instead of raising. ``reader`` can be injected for tests or
    virtual filesystems; ``cache`` can be a dict or JSON file path keyed by
    ``(real_path, mtime_ns, size, scheme_version)``.
    """
    feature_specs = tuple(specs) if specs is not None else DEFAULT_FEATURES
    raw = Path(tela_binary)
    binary_path = str(raw)

    try:
        st = raw.stat()
    except FileNotFoundError:
        return _error_evidence(
            binary_path,
            code="missing_binary",
            message=f"tela binary not found: {binary_path}",
            specs=feature_specs,
        )
    except PermissionError as exc:
        return _error_evidence(
            binary_path,
            code="permission_denied",
            message=f"cannot stat tela binary {binary_path}: {exc}",
            specs=feature_specs,
        )
    except OSError as exc:
        return _error_evidence(
            binary_path,
            code="stat_error",
            message=f"cannot stat tela binary {binary_path}: {exc}",
            specs=feature_specs,
        )

    if not stat_module.S_ISREG(st.st_mode):
        return _error_evidence(
            binary_path,
            code="not_a_file",
            message=f"tela binary path is not a regular file: {binary_path}",
            specs=feature_specs,
        )
    if st.st_size <= 0:
        return _error_evidence(
            binary_path,
            code="empty_binary",
            message=f"tela binary is empty: {binary_path}",
            specs=feature_specs,
            real_path=os.path.realpath(raw),
            mtime_ns=st.st_mtime_ns,
            size=st.st_size,
        )

    real_path = os.path.realpath(raw)
    key = cache_key(real_path, st.st_mtime_ns, st.st_size, SCHEME_VERSION)
    cached = _cache_lookup(cache, key)
    if cached is not None:
        return cached

    cuda_info = inspect_tela_binary(raw)
    scan_files = _dedupe_files([raw, *_discover_companions(raw), *_resolve_extra_files(raw, extra_files)])
    active_reader = reader or default_reader
    outcome = _scan_targets(scan_files, feature_specs, active_reader, chunk_size, max_bytes)

    incomplete = outcome.incomplete or outcome.truncated
    features: dict[str, bool | str] = {}
    evidence: dict[str, tuple[str, ...]] = {}
    for spec in feature_specs:
        hits = outcome.found.get(spec.name) or []
        if hits:
            features[spec.name] = True
            evidence[spec.name] = tuple(hits)
        elif outcome.error is not None or incomplete:
            features[spec.name] = UNKNOWN
            evidence[spec.name] = ()
        else:
            features[spec.name] = False
            evidence[spec.name] = ()

    notes: list[str] = []
    notes.extend(outcome.notes)
    notes.extend(cuda_info.notes)
    notes.append(
        f"scanned {outcome.scanned_bytes} bytes from {len(outcome.scanned_files)} file(s); "
        f"features={sum(1 for value in features.values() if value is True)} true, "
        f"{sum(1 for value in features.values() if value is False)} false, "
        f"{sum(1 for value in features.values() if value is UNKNOWN)} unknown"
    )
    if outcome.error is not None:
        notes.append(f"probe error ({outcome.error_code}): {outcome.error}")

    result = CapabilityEvidence(
        features=features,
        evidence=evidence,
        cuda_version=cuda_info.cuda_version,
        cuda_runtime_files=cuda_info.runtime_files,
        binary_path=binary_path,
        real_path=real_path,
        mtime_ns=st.st_mtime_ns,
        size=st.st_size,
        probed_at=time.time(),
        scheme_version=SCHEME_VERSION,
        files_scanned=tuple(outcome.scanned_files),
        notes=tuple(notes),
        error=outcome.error,
        error_code=outcome.error_code,
        cached=False,
    )
    if result.error is None and not incomplete:
        _cache_store(cache, key, result)
    return result


# ---------------------------------------------------------------------------
# Compatibility hints for CapabilityReport
# ---------------------------------------------------------------------------
def _tri_value(value: Any) -> str:
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return "unknown"


def to_capability_hints(evidence: CapabilityEvidence | Mapping[str, Any]) -> dict[str, Any]:
    """Return plain-dict hints ready to merge into a ``CapabilityReport``.

    ``features`` uses ``"yes"``/``"no"``/``"unknown"`` so callers can convert
    each value with ``Tri(value)``. No unmerged module is imported here; the
    helper is duck-typed on ``CapabilityEvidence`` or its serialized dict.
    """
    if isinstance(evidence, Mapping):
        ev = CapabilityEvidence.from_dict(evidence)
    else:
        ev = evidence
    features = {str(name): _tri_value(value) for name, value in ev.features.items()}
    return {
        "engine": "tela",
        "source": "binary_probe",
        "scheme_version": ev.scheme_version,
        "binary_path": ev.binary_path,
        "binary_mtime_ns": ev.mtime_ns,
        "binary_size": ev.size,
        "cuda_version": ev.cuda_version or UNKNOWN,
        "features": features,
        "evidence": {name: list(hits) for name, hits in ev.evidence.items()},
        "notes": list(ev.notes),
        "probed_at": ev.probed_at,
        "cached": ev.cached,
        "error": ev.error,
        "error_code": ev.error_code,
    }


def evidence_to_dict(evidence: CapabilityEvidence) -> dict[str, Any]:
    """Serialise evidence (thin alias of ``evidence.to_dict()``)."""
    return evidence.to_dict()


def cuda_runtime_info_to_dict(info: CudaRuntimeInfo) -> dict[str, Any]:
    return asdict(info)
