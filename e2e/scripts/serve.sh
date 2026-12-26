#!/usr/bin/env bash
# Start a throwaway Eltmo server for the e2e suite: sign-in on, empty data folder, known admin.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
PORT="${E2E_PORT:-8765}"
export ELTMO_DATA_DIR="${E2E_DATA_DIR:-$ROOT/e2e/.e2e-data}"
if [ -z "${E2E_KEEP_DATA:-}" ]; then rm -rf "$ELTMO_DATA_DIR"; fi
mkdir -p "$ELTMO_DATA_DIR"
export ELTMO_AUTH=on
export ELTMO_ADMIN_USER="${E2E_ADMIN_USER:-admin}"
export ELTMO_ADMIN_PASSWORD="${E2E_ADMIN_PASSWORD:-E2e-admin-pass-1}"
export ELTMO_SECRET_KEY="e2e-secret-key-e2e-secret-key-0123456789"
export ELTMO_PUBLIC_URL="http://127.0.0.1:$PORT"
export ELTMO_DEMO_PROJECT=off
export ELTMO_ALLOW_SHARED_DATABASE=on  # the sample project has one DuckDB file for every environment
# the stand-in AI provider of 13-ai.spec.ts runs on this machine
export ELTMO_ALLOW_PRIVATE_URLS=true
export DBT_SEND_ANONYMOUS_USAGE_STATS=false
# A stand-in GitHub: the project's origin is a local bare repository whose path ends in github.com/e2e-org/retail-demo.git
# (the app recognises GitHub repos by that path), and pull request API calls go to the stub the test run starts.
GITDIR="$ROOT/e2e/.e2e-git"
if [ -z "${E2E_KEEP_DATA:-}" ]; then rm -rf "$GITDIR"; fi
mkdir -p "$GITDIR"
cat > "$GITDIR/gitconfig" <<CFG
[user]
	name = E2E
	email = e2e@eltmo.local
[init]
	defaultBranch = main
[protocol "file"]
	allow = always
CFG
export GIT_CONFIG_GLOBAL="$GITDIR/gitconfig"
export ELTMO_GITHUB_API_URL="http://127.0.0.1:${E2E_GITHUB_PORT:-8766}"
# dlt pipelines in the demo call this instead of the real weather API (a stub the test run starts)
export OPEN_METEO_URL="http://127.0.0.1:${E2E_WEATHER_PORT:-8767}/v1/archive"
if [ ! -f "$ROOT/frontend/dist/index.html" ]; then
  (cd "$ROOT/frontend" && npm ci --silent && npm run build)
fi
PY="${E2E_PYTHON:-python3}"
cd "$ROOT/backend"
exec "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" --log-level warning
