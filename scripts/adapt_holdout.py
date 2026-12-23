"""Leave out of a golden set the questions the benchmark cannot use, the same ones for every arm.

Writes `<out>/golden.jsonl` and `<out>/exclusions.json` (ids and reasons). No question, answer,
quote or document is edited: a record is kept as it is or left out, and keys a golden item does not
have are dropped. More than `--max-excluded` exclusions writes nothing and exits 1. Only ids,
reasons, key names and counts are printed, never text.

    python ../scripts/adapt_holdout.py --corpus <dir> --golden <file>.jsonl --out <dir>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from retrivex.bench.golden import dump_jsonl, load_corpus
from retrivex.bench.heldout import MAX_EXCLUDED, split_items


def read_records(paths: list[Path]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in paths:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                sys.exit(f"error: {path.name} line {number}: not valid JSON")
            if not isinstance(record, dict):
                sys.exit(f"error: {path.name} line {number}: expected a JSON object")
            records.append(record)
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--golden", type=Path, nargs="+", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--max-excluded", type=int, default=MAX_EXCLUDED)
    args = parser.parse_args()

    records = read_records(args.golden)
    items, excluded, dropped = split_items(records, load_corpus(args.corpus))
    print(f"records: {len(records)}, kept: {len(items)}, excluded: {len(excluded)}")
    if dropped:
        print(f"unknown keys dropped: {', '.join(dropped)}")
    for entry in excluded:
        print(f"excluded {entry['id']}: {entry['reason']}")
    if len(excluded) > args.max_excluded:
        sys.exit(f"error: more than {args.max_excluded} questions excluded; stop and report")
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "golden.jsonl").write_text(dump_jsonl(items), encoding="utf-8")
    (args.out / "exclusions.json").write_text(
        json.dumps(excluded, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
