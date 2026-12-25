#!/usr/bin/env bash
# Lists the feature IDs of docs/features.md that no test claims with a "covers:" tag.
# Tests tag themselves with e.g. "# covers: F-CHK-03, X-RL-01" (any comment style).
# IDs that docs/features.md marks "not built (deferred)" need no test.
# Exit code: 0; with --strict (or STRICT=1) 1 when an ID is uncovered or the list cannot be read.
set -euo pipefail

strict="${STRICT:-0}"
for arg in "$@"; do
  case "$arg" in
    --strict) strict=1 ;;
    *)
      echo "usage: feature-coverage.sh [--strict]" >&2
      exit 2
      ;;
  esac
done

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
features="${FEATURES:-$root/docs/features.md}"
if [ -n "${TEST_DIRS:-}" ]; then
  IFS=: read -ra dirs <<<"$TEST_DIRS"
else
  dirs=("$root/backend/tests" "$root/frontend/src" "$root/frontend/e2e")
fi

found=()
for d in "${dirs[@]}"; do
  [ -d "$d" ] && found+=("$d")
done

rows="$(grep -E '^\| (F|X)-[A-Z]+-[0-9]+ \|' "$features" || true)"
if [ -z "$rows" ]; then
  echo "no feature IDs in $features" >&2
  exit 1
fi
wanted="$(printf '%s\n' "$rows" | grep -vF '| not built (deferred) |' | awk '{print $2}' | sort -u)"
deferred="$(printf '%s\n' "$rows" | grep -cF '| not built (deferred) |' || true)"

covered="$(
  if [ "${#found[@]}" -gt 0 ]; then
    grep -rhoE 'covers:[^"]*' "${found[@]}" --include='*.py' --include='*.ts' --include='*.tsx' 2>/dev/null \
      | grep -oE '[FX]-[A-Z]+-[0-9]+' | sort -u || true
  fi
)"

total="$(printf '%s\n' "$wanted" | grep -c . || true)"
uncovered="$(comm -23 <(printf '%s\n' "$wanted") <(printf '%s\n' "$covered"))"
n_unc="$(printf '%s\n' "$uncovered" | grep -c . || true)"

echo "feature IDs to test: $total, covered: $((total - n_unc)), uncovered: $n_unc (deferred: $deferred)"
if [ "$n_unc" -gt 0 ]; then
  echo "-- uncovered --"
  printf '%s\n' "$uncovered"
fi
if [ "$strict" = "1" ] && [ "$n_unc" -gt 0 ]; then
  exit 1
fi
