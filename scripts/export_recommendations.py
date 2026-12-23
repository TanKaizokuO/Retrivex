"""Write what the rules of one `retrivex` tree recommend for each group of a corpus.

It imports whatever `retrivex` is on `PYTHONPATH`, so older rules are read from an older tree
without changing the working one, and uses only what that tree already had at `review/R3`. The file
goes to `retrivex bench calibrate --recommendations`, which measures it with today's harness.

    PYTHONPATH=<old tree>/backend/src python ../scripts/export_recommendations.py \
        --corpus <dir> --embedder BAAI/bge-small-en-v1.5 --out <file>.json

Offline: a local model's weights must already be in the cache.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"  # before any model library is imported: never download

import retrivex
from retrivex.bench.calibrate import group_recommendation, offline_settings
from retrivex.bench.golden import load_corpus
from retrivex.recommend.modifiers import RULES_REVISION


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--embedder", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    print(f"retrivex: {retrivex.__file__}")
    print(f"RULES_REVISION: {RULES_REVISION}")
    docs = load_corpus(args.corpus)
    settings = offline_settings(args.embedder)
    groups = {
        name: group_recommendation([d for d in docs if d.group == name], settings)
        for name in sorted({d.group for d in docs})
    }
    data = {"rules_revision": RULES_REVISION, "embedder": args.embedder, "groups": groups}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {args.out} ({len(groups)} groups)")


if __name__ == "__main__":
    main()
