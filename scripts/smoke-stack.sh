#!/usr/bin/env bash
# Starts a fresh demo stack as the compose project `retrivex-smoke` on 127.0.0.1:3100, runs the
# browser smoke test against it and removes that project with its volumes. Writes logs/smoke.log
# and, at the end, the exit status to logs/smoke.done.
set -uo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
port=3100

smoke() (
  set -euo pipefail
  cd "$root"
  command -v pnpm >/dev/null || source "${NVM_DIR:-$HOME/.nvm}/nvm.sh"

  tmp=$(mktemp -d)
  export RETRIVEX_ENV_FILE="$tmp/smoke.env" RETRIVEX_BIND=127.0.0.1 RETRIVEX_PORT=$port
  compose=(docker compose -p retrivex-smoke --env-file "$RETRIVEX_ENV_FILE")
  cleanup() {
    status=$?
    if [[ $status -ne 0 ]]; then
      "${compose[@]}" logs --tail 60 || true
    fi
    "${compose[@]}" down -v --remove-orphans || status=1
    rm -rf "$tmp"
    exit "$status"
  }
  scripts/demo-env.sh "$RETRIVEX_ENV_FILE"
  trap cleanup EXIT

  "${compose[@]}" up -d --build --wait --wait-timeout 300
  cd frontend
  PLAYWRIGHT_BASE_URL="http://127.0.0.1:$port" pnpm exec playwright test
)

mkdir -p "$root/logs"
rm -f "$root/logs/smoke.done"
smoke 2>&1 | tee "$root/logs/smoke.log"
status=${PIPESTATUS[0]}
echo "$status" >"$root/logs/smoke.done"
exit "$status"
