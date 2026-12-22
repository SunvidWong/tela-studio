"""Physical GPU index allowlist shared by leases, scheduler and generation.

Until a multi-instance ``tela serve`` pool exists there is at most one real
GPU execution target per process.  ``TELA_GPU_INDICES`` (default ``0``) is the
authoritative set of indices that are considered real/admissible; any other
index must be rejected instead of creating a parallel admission bucket.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

GPU_INDICES_ENV = "TELA_GPU_INDICES"
DEFAULT_GPU_INDEX = 0
MAX_GPU_INDEX = 31


def parse_gpu_indices(raw: str | None) -> tuple[int, ...] | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    result: list[int] = []
    for part in text.replace(";", ",").split(","):
        token = part.strip()
        if not token:
            continue
        try:
            value = int(token)
        except ValueError:
            continue
        if 0 <= value <= MAX_GPU_INDEX and value not in result:
            result.append(value)
    return tuple(sorted(result)) if result else None


def allowed_gpu_indices(env: Mapping[str, str] | None = None) -> tuple[int, ...]:
    source = os.environ if env is None else env
    parsed = parse_gpu_indices(source.get(GPU_INDICES_ENV))
    if parsed is not None:
        return parsed
    # When TELA_GPU_INDICES is not configured, always keep GPU 0 plus the
    # configured tela serve GPU so a serve bound to e.g. GPU 1 can still lease
    # its own device (default allowlist previously rejected it and the render
    # queued forever).
    result = {DEFAULT_GPU_INDEX}
    serve_index = _env_serve_gpu_index(source)
    if serve_index is not None:
        result.add(serve_index)
    return tuple(sorted(result))


def explicit_gpu_indices(env: Mapping[str, str] | None = None) -> tuple[int, ...] | None:
    """Return the parsed explicit ``TELA_GPU_INDICES`` allowlist, if set."""

    source = os.environ if env is None else env
    return parse_gpu_indices(source.get(GPU_INDICES_ENV))


def _env_serve_gpu_index(source: Mapping[str, str]) -> int | None:
    for name in ("TELA_SERVE_GPU_INDEX", "TELA_TELA_GPU_INDEX"):
        raw = source.get(name)
        if raw is None:
            continue
        text = str(raw).strip()
        if not text:
            continue
        try:
            value = int(text)
        except ValueError:
            continue
        if 0 <= value <= MAX_GPU_INDEX:
            return value
    return None


def gpu_key(gpu_index: int | None) -> int:
    """Normalise ``gpu_index`` for admission/lookup (None == GPU 0)."""

    return DEFAULT_GPU_INDEX if gpu_index is None else int(gpu_index)


__all__ = [
    "DEFAULT_GPU_INDEX",
    "GPU_INDICES_ENV",
    "MAX_GPU_INDEX",
    "allowed_gpu_indices",
    "explicit_gpu_indices",
    "gpu_key",
    "parse_gpu_indices",
]
