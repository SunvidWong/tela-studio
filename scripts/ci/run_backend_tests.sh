#!/usr/bin/env bash
# Reproduce the CI "backend" job locally:
#   editable install with mcp + test extras -> ruff check -> compileall -> pytest -q
# The SDK is importable through backend/pyproject.toml pythonpath without
# installing it; set TELA_SDK_INSTALL=1 to also install sdk editable (needed
# only for the console-script smoke, and requires build deps / network).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BACKEND_DIR="$REPO_ROOT/backend"
VENV_DIR="${VENV_DIR:-$REPO_ROOT/.venv}"

if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  PYTHON_BIN="${PYTHON_BIN:-}"
  if [[ -z "$PYTHON_BIN" ]]; then
    if command -v python3.12 >/dev/null 2>&1; then
      PYTHON_BIN="python3.12"
    elif command -v uv >/dev/null 2>&1; then
      echo "==> Creating $VENV_DIR with uv (Python 3.12)"
      uv venv --python 3.12 --seed "$VENV_DIR"
    else
      PYTHON_BIN="python3"
    fi
  fi
  if [[ -n "${PYTHON_BIN:-}" ]]; then
    echo "==> Creating $VENV_DIR with $PYTHON_BIN"
    "$PYTHON_BIN" -m venv "$VENV_DIR"
  fi
fi

PY="$VENV_DIR/bin/python"
if [[ ! -x "$PY" ]]; then
  echo "error: failed to create virtualenv at $VENV_DIR" >&2
  exit 1
fi

echo "==> Python: $("$PY" --version)"
cd "$BACKEND_DIR"
"$PY" -m pip install -e ".[mcp,test]"
if [[ "${TELA_SDK_INSTALL:-0}" == "1" ]]; then
  "$PY" -m pip install -e ../sdk
fi
"$PY" -m ruff check . ../sdk ../scripts/adapters ../scripts/resolve ../scripts/secret_scan.py
"$PY" -m compileall -q app tests ../sdk ../scripts/adapters ../scripts/resolve ../scripts/secret_scan.py
"$PY" "$REPO_ROOT/scripts/secret_scan.py" --root "$REPO_ROOT" --scope tracked --no-local-env
"$PY" -m pytest -q
