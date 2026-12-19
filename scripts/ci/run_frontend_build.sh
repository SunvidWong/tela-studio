#!/usr/bin/env bash
# Reproduce the CI "frontend" job locally: npm ci -> npm run build (tsc + vite).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
FRONTEND_DIR="$REPO_ROOT/frontend"
CACHE_BASE="${TMPDIR:-/tmp}"
export npm_config_cache="${npm_config_cache:-${CACHE_BASE%/}/tela-npm-cache}"

NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]')"
if [[ "$NODE_MAJOR" != "22" && "$NODE_MAJOR" != "24" ]]; then
  echo "warning: CI uses Node 22; local Node is $(node --version)" >&2
fi

echo "==> Node $(node --version), npm_config_cache=$npm_config_cache"
cd "$FRONTEND_DIR"
npm ci
npm run build
