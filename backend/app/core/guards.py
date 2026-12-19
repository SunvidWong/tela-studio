"""Application writes only: OS pagefile and crash dumps are outside this guard.

The subprocess environment layout mirrors ``scripts/windows/env.ps1`` (the M0
``<tela-root>`` layout) so Windows workbench paths and backend-injected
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


def build_env(data_root, base=None):
    root = Settings(data_root=data_root).data_root
    env = dict(os.environ if base is None else base)
    for name, relative in PATHS.items():
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise ValueError(name)
        path.mkdir(parents=True, exist_ok=True)
        env[name] = str(path)
    env.update(NON_PATH_ENV)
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
