"""Application writes only: OS pagefile and crash dumps are outside this guard.

The subprocess environment layout mirrors ``scripts/windows/env.ps1``
(configured via ``TELA_WORKBENCH_ROOT``) so Windows workbench paths and backend-injected
subprocess paths stay identical: ``temp``, ``projects/tela-output``,
``cache/tela[/spill]``, ``models/ollama``, ``models/h3`` and the shared caches.
"""

import os
import time
from pathlib import Path

from .config import Settings

PATHS = {
    "TELA_WORKBENCH_ROOT": ".",
    "TMP": "temp",
    "TEMP": "temp",
    "TMPDIR": "temp",
    "HF_HOME": "cache/hf",
    "TORCH_HOME": "cache/torch",
    "CUDA_CACHE_PATH": "cache/cuda",
    "TRITON_CACHE_DIR": "cache/triton",
    "PYTHONPYCACHEPREFIX": "cache/pycache",
    "PIP_CACHE_DIR": "cache/pip",
    "npm_config_cache": "cache/npm",
    "NODE_COMPILE_CACHE": "cache/node-compile-cache",
    "OLLAMA_MODELS": "models/ollama",
    "H3_MODELS": "models/h3",
    "H3_CACHE": "cache/h3",
    "TELA_OUTPUT_DIR": "projects/tela-output",
    "TELA_MODELS": "models/h3",
    "TELA_CACHE": "cache/tela",
    "TELA_SPILL_DIR": "cache/tela/spill",
}

NON_PATH_ENV = {
    "COMFYUI_MODELS": "off",
}


def apply_ascii_path_env(
    env,
    *,
    data_root=None,
    alias_root=None,
    anchor_root=None,
    paths=None,
    force=False,
    ops=None,
):
    """Route known env path variables through the Windows ASCII alias layer.

    POSIX hosts are a no-op (unless ``force=True``) because tela/ffmpeg open
    UTF-8 paths natively there; on Windows the conversion matches
    :func:`app.core.paths.prepare_tela_paths` / :func:`build_ascii_env`.
    The input mapping is never mutated and unrelated keys are preserved
    byte-for-byte.  Any alias-layer failure falls back to the original env.
    """

    original = dict(env)
    if os.name != "nt" and not force:
        return original
    try:
        from .paths import build_ascii_env

        return build_ascii_env(
            original,
            paths=paths,
            data_root=data_root,
            alias_root=alias_root,
            anchor_root=anchor_root,
            ops=ops,
        )
    except Exception:  # pragma: no cover - defensive fallback
        return original


def build_env(data_root, base=None, *, ascii_paths=False, alias_root=None):
    root = Settings(data_root=data_root).data_root
    env = dict(os.environ if base is None else base)
    for name, relative in PATHS.items():
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise ValueError(name)
        path.mkdir(parents=True, exist_ok=True)
        env[name] = str(path)
    env.update(NON_PATH_ENV)
    if ascii_paths:
        env = apply_ascii_path_env(env, data_root=root, alias_root=alias_root)
    return env


def scan_c_recent(hours=24):
    if os.name != "nt":
        return {"skipped": True}
    cutoff = time.time() - hours * 3600
    recent = []
    errors = []
    for folder, _, files in os.walk("C:/", onerror=lambda e: errors.append(e.filename)):
        for name in files:
            path = Path(folder) / name
            try:
                if path.stat().st_ctime >= cutoff:
                    recent.append(str(path))
            except OSError:
                errors.append(str(path))
    return {"skipped": False, "files": recent, "errors": errors}
