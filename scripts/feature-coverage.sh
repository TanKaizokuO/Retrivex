#!/usr/bin/env bash
# Informational until P39: list feature IDs that no test claims via a "covers:" tag.
# Tests tag themselves with e.g. "# covers: F-CHK-03, X-RL-01" (any comment style).
# Known IDs: spec section 2 (lines 199-406) plus the new X-* IDs from BUILD_PLAN.md section 2.1.
# Exit code is 0 unless STRICT=1 and some IDs are uncovered.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
spec="${SPEC:-$root/Retrivex-FEATURE_SPEC.md}"
plan="${PLAN:-$root/BUILD_PLAN.md}"

dirs=()
for d in backend/tests frontend/src frontend/e2e; do
  [ -d "$root/$d" ] && dirs+=("$root/$d")
done

all_ids="$(
  {
    awk 'NR >= 199 && NR <= 406 { if (match($0, /^\| F-[A-Z]+-[0-9]+ /)) print substr($0, 3, RLENGTH - 3) }' "$spec"
    grep -oE '^\| X-[A-Z]+-[0-9]+ ' "$plan" | tr -d '| '
  } | sort -u
)"

covered="$(
  if [ "${#dirs[@]}" -gt 0 ]; then
    grep -rhoE 'covers:[^"]*' "${dirs[@]}" --include='*.py' --include='*.ts' --include='*.tsx' 2>/dev/null \
      | grep -oE '[FX]-[A-Z]+-[0-9]+' | sort -u || true
  fi
)"

total="$(printf '%s\n' "$all_ids" | grep -c . || true)"
uncovered="$(comm -23 <(printf '%s\n' "$all_ids") <(printf '%s\n' "$covered"))"
n_unc="$(printf '%s\n' "$uncovered" | grep -c . || true)"

echo "feature IDs known: $total, covered: $((total - n_unc)), uncovered: $n_unc"
if [ "$n_unc" -gt 0 ]; then
  echo "-- uncovered --"
  printf '%s\n' "$uncovered"
fi
if [ "${STRICT:-0}" = "1" ] && [ "$n_unc" -gt 0 ]; then
  exit 1
fi
