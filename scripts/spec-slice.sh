#!/usr/bin/env bash
# Print the spec slices for one or more feature IDs, so nobody reads the 691 KB spec whole.
#   scripts/spec-slice.sh F-CHK-03 [F-CHK-04 ...]
# For each ID: the section-3 block (first "### <ID>" header up to the next ##/### header),
# the section-10 block (second occurrence of the same header), and grep hits for the ID
# in lines 3816-4292 (sections 8 and 9).
# The spec is not part of this repository: name your copy with SPEC=/path/to/spec.md.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
spec="${SPEC:-$root/Retrivex-FEATURE_SPEC.md}"

if [ "$#" -eq 0 ]; then
  echo "usage: $0 ID [ID...]   (e.g. F-CHK-03)" >&2
  exit 2
fi
if [ ! -f "$spec" ]; then
  echo "spec not found: $spec (it is not part of this repository; set SPEC=/path/to/spec.md)" >&2
  exit 1
fi

for id in "$@"; do
  for occ in 1 2; do
    if [ "$occ" -eq 1 ]; then label="s3"; else label="s10"; fi
    awk -v id="$id" -v want="$occ" -v label="$label" '
      BEGIN { seen = 0; on = 0; n = 0 }
      {
        isHeader = ($0 ~ /^(##|###) /)
        if (on && isHeader) { on = 0; done = 1 }
        if (done) next
        if (!on && index($0, "### " id " ") == 1) {
          seen++
          if (seen == want) { on = 1; start = NR }
        }
        if (on) { buf[n++] = $0; last = NR }
      }
      END {
        if (n == 0) { printf("== %s %s: not found ==\n", id, label); exit }
        printf("== %s %s (lines %d-%d) ==\n", id, label, start, last)
        for (i = 0; i < n; i++) print buf[i]
      }' "$spec"
    echo
  done
  echo "== $id mentions in sections 8-9 (lines 3816-4292) =="
  awk -v id="$id" 'NR >= 3816 && NR <= 4292 && index($0, id) { printf("%d:%s\n", NR, substr($0, 1, 240)) }' "$spec" || true
  echo
done
