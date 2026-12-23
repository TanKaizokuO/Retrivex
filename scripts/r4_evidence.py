"""R4 evidence: the chunkers the recommender's rules choose, measured per document group.

Writes `bench/results/r4_evidence.json`. Offline: the weights must already be in the local cache.
The committed file is reproduced, from `backend/` with the `local` extra installed, by

    OMP_NUM_THREADS=4 UV_PROJECT_ENVIRONMENT=.venv-local \\
        nice -n 10 uv run --no-sync python ../scripts/r4_evidence.py --cross-encoder

`measured` holds this script's own sweeps: each document group searched on its own, hybrid
retrieval, each chunker with no reranker and with the lexical one. `derived` holds the figures the
R4 reasoning quotes, computed from `measured` and from the committed revision 2 calibration runs.
Metrics are deterministic; the timestamp, commit and cross-encoder latency are not.
`--derive-only` recomputes `derived` from the cells already measured, without a model.

Every figure is in-sample: four groups of 15 to 25 agent-written questions.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

os.environ["HF_HUB_OFFLINE"] = "1"  # before any model library is imported: never download

from retrivex.bench import report
from retrivex.bench.calibrate import offline_settings
from retrivex.bench.cli import DEFAULT_CORPUS, DEFAULT_GOLDEN, DEFAULT_SWEEP, ROOT
from retrivex.bench.config import RerankerSpec, SweepSpec, load_sweep
from retrivex.bench.golden import load_corpus, load_golden
from retrivex.bench.sweep import BUDGET_MRR, EmbeddingCache, run_sweep
from retrivex.chunking.base import ChunkConfig
from retrivex.providers.llm.fake import FakeLLM

HASH = "retrivex-hash-384"
BGE = "BAAI/bge-small-en-v1.5"
CALIBRATIONS = {HASH: "calibration_v2", BGE: "calibration_bge_v2"}
OUTPUT = Path("bench/results/r4_evidence.json")
MRR = report.MRR_KEY
TOLERANCE = 1e-9

DEFAULT = "recursive-512/50"
CODE = "code_aware-400/0"
# (method, size, overlap): the default, what today's rules pick in-sample, the size of the
# hierarchical_headings rule (which never fires in-sample) and the larger default not adopted.
CHUNKERS = (
    ("recursive", 512, 50),
    ("code_aware", 400, 0),
    ("paragraph", 400, 50),
    ("heading_based", 512, 50),
    ("heading_based", 600, 75),
    ("heading_based", 700, 100),
    ("recursive", 1024, 100),
)


def chunker_key(method: str, size: int, overlap: int) -> str:
    return f"{method}-{size}/{overlap}"


def mean(values: Iterable[float]) -> float:
    items = list(values)
    return sum(items) / len(items)


def load_grid(embedder: str) -> Grid:
    path = ROOT / "bench/results" / CALIBRATIONS[embedder] / report.RESULTS_JSON
    return Grid(json.loads(path.read_text(encoding="utf-8")))


def summarise(embedder: str, measured: dict[str, Any]) -> dict[str, Any]:
    grid = load_grid(embedder)
    return {
        "calibration": CALIBRATIONS[embedder],
        "cells_equal_to_calibration": check_against_grid(measured, grid),
        "measured": measured,
        "derived": derive(measured, grid, embedder != HASH),
    }


def write(path: Path, document: dict[str, Any]) -> None:
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {path}", file=sys.stderr)


# -- this script's own sweeps --------------------------------------------------------------------


async def measure(
    base: SweepSpec, embedder: str, cross_encoder: bool, cache: EmbeddingCache
) -> dict[str, Any]:
    docs = load_corpus(ROOT / DEFAULT_CORPUS)
    items = load_golden(ROOT / DEFAULT_GOLDEN)
    settings = offline_settings(embedder)
    hybrid = [r for r in base.retrievers if r.name == "hybrid"]
    chunkers = [ChunkConfig(method=m, chunk_size=s, overlap=o) for m, s, o in CHUNKERS]
    grids = [(chunkers, ["none", "flashrank"])]
    if cross_encoder:
        grids.append((chunkers[:1], ["bge"]))

    groups: dict[str, Any] = {}
    for group in sorted({d.group for d in docs}):
        members = [d.name for d in docs if d.group == group]
        cells: list[dict[str, Any]] = []
        questions = 0
        for grid_chunkers, rerankers in grids:
            spec = base.model_copy(
                update={
                    "chunkers": grid_chunkers,
                    "embedding_models": [embedder],
                    "retrievers": hybrid,
                    "rerankers": [RerankerSpec(name=n) for n in rerankers],
                    "groups": [group],
                    "documents": members,
                }
            )
            run = await run_sweep(spec, docs, items, settings=settings, llm=FakeLLM(), cache=cache)
            questions = run.golden_counts["answerable"]
            for config, result in zip(spec.configs(), run.configs, strict=True):
                if result.status != "ok":
                    raise SystemExit(f"{group}: {result.label} failed: {result.error}")
                c = config.chunker
                cell = {
                    "id": result.id,
                    "chunker": chunker_key(c.method, c.chunk_size, c.overlap),
                    "reranker": config.reranker.name,
                    MRR: result.metrics[MRR],
                    BUDGET_MRR: result.metrics[BUDGET_MRR],
                    "chunks": int(result.chunks["count"]),
                }
                if config.reranker.name == "bge":  # the only slow cell; wall clock, one run
                    cell["latency_ms"] = {
                        k: round(result.latency_ms[k]) for k in ("p50", "p95", "mean")
                    }
                cells.append(cell)
        groups[group] = {"questions": questions, "cells": cells}
    return {"candidate_pool": base.breadth, "groups": groups}


# -- the committed calibration runs --------------------------------------------------------------


class Grid:
    """The cells of a calibration run without the stubbed LLM reranker, per group."""

    def __init__(self, document: dict[str, Any]) -> None:
        spec = SweepSpec.model_validate(document["spec"])
        configs = {
            c.config_id: (
                chunker_key(c.chunker.method, c.chunker.chunk_size, c.chunker.overlap),
                c.retriever.name,
                c.reranker.name,
            )
            for c in spec.configs()
            if c.reranker.name != "llm_pointwise"
        }
        self.groups: dict[str, dict[tuple[str, str, str], dict[str, Any]]] = {
            g["group"]: {configs[c["id"]]: c for c in g["cells"] if c["id"] in configs}
            for g in document["groups"]
        }
        self.info = {g["group"]: g for g in document["groups"]}
        self.headline = document["headline"]

    def keys(self) -> list[tuple[str, str, str]]:
        return list(next(iter(self.groups.values())))

    def pairs(self, left: dict[str, str], right: dict[str, str]) -> dict[str, Any]:
        """Cells that differ only as `left` and `right` say, compared by MRR@10. The means are
        weighted by each group's questions, as in the benchmark report."""
        names = ("chunker", "retriever", "reranker")
        out: list[tuple[float, float]] = []
        weights: list[int] = []
        for group, cells in self.groups.items():
            for key, cell in cells.items():
                axes = dict(zip(names, key, strict=True))
                if any(axes[k] != v for k, v in left.items()):
                    continue
                other = tuple({**axes, **right}[n] for n in names)
                out.append((cell["metrics"][MRR], cells[other]["metrics"][MRR]))  # type: ignore[index]
                weights.append(self.info[group]["golden_counts"]["answerable"])

        def weighted(values: Iterable[float]) -> float:
            return sum(v * w for v, w in zip(values, weights, strict=True)) / sum(weights)

        deltas = [b - a for a, b in out]
        return {
            "pairs": len(out),
            "mean_left": weighted(a for a, _ in out),
            "mean_right": weighted(b for _, b in out),
            "right_better": sum(d > TOLERANCE for d in deltas),
            "right_worse": sum(d < -TOLERANCE for d in deltas),
            "equal": sum(abs(d) <= TOLERANCE for d in deltas),
        }

    def regrets(self, metric: str) -> dict[str, float]:
        """Mean regret over the groups of every grid cell, smallest first."""
        best = {g: max(c["metrics"][metric] for c in cells.values()) for g, cells in self.items()}
        out = {
            " ".join(key): mean(
                best[g] - cells[key]["metrics"][metric] for g, cells in self.items()
            )
            for key in self.keys()
        }
        return dict(sorted(out.items(), key=lambda kv: kv[1]))

    def items(self) -> Iterable[tuple[str, dict[tuple[str, str, str], dict[str, Any]]]]:
        return self.groups.items()


def check_against_grid(measured: dict[str, Any], grid: Grid) -> int:
    """Every cell the calibration run also measured must have the same score."""
    compared = 0
    for group, data in measured["groups"].items():
        exact = grid.info[group]["recommended_cell"]
        for cell in data["cells"]:
            reranker = "bm25" if cell["reranker"] == "flashrank" else cell["reranker"]
            twins = [grid.groups[group].get((cell["chunker"], "hybrid", reranker))]
            twins.append(exact if exact["id"] == cell["id"] else None)
            for twin in filter(None, twins):
                if abs(twin["metrics"][MRR] - cell[MRR]) > TOLERANCE:
                    raise SystemExit(f"{group}: {cell} differs from the calibration run")
                compared += 1
    return compared


def derive(measured: dict[str, Any], grid: Grid, real_embedder: bool) -> dict[str, Any]:
    reranker = "none" if real_embedder else "flashrank"  # what the R4 rules would use
    scores = {
        group: {(c["chunker"], c["reranker"]): c for c in data["cells"]}
        for group, data in measured["groups"].items()
    }
    today = {
        group: chunker_key(*(info["recommendation"]["primaries"]["chunking"][k] for k in keys))
        for group, info in grid.info.items()
        for keys in [("method", "chunk_size", "overlap")]
    }

    def against_default(chunker: str) -> dict[str, float]:
        return {g: s[chunker, reranker][MRR] - s[DEFAULT, reranker][MRR] for g, s in scores.items()}

    expected: dict[str, Any] = {}
    for group, cells in grid.groups.items():
        chunker = CODE if today[group] == CODE else DEFAULT
        pick = scores[group][chunker, reranker]
        fixed = scores[group][DEFAULT, "none"]
        row: dict[str, Any] = {"chunker": chunker, "reranker": reranker}
        for name, metric in (("", MRR), ("_2000c", BUDGET_MRR)):
            # An off-grid pick counts towards the best, as in the calibration headline.
            best = max(pick[metric], *(c["metrics"][metric] for c in cells.values()))
            grid_best = max(c["metrics"][metric] for c in cells.values())
            row |= {f"score{name}": pick[metric], f"best{name}": best}
            row[f"regret{name}"] = best - pick[metric]
            # The default and a random cell against the same best as the new rules.
            row[f"default_regret{name}"] = best - fixed[metric]
            row[f"random_regret{name}"] = mean(best - c["metrics"][metric] for c in cells.values())
            row[f"best_off_grid_gain{name}"] = best - grid_best
        expected[group] = row

    def views(view: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
        return {"mrr@10": view(grid.headline), BUDGET_MRR: view(grid.headline["budget"])}

    hybrid_none = {"retriever": "hybrid", "reranker": "none"}
    result: dict[str, Any] = {
        "reranker_of_the_new_rules": reranker,
        "todays_chunker": today,
        "chunker_minus_default": {
            chunker_key(*c): against_default(chunker_key(*c)) for c in CHUNKERS[1:]
        },
        "rerank_hybrid_none_to_bm25": grid.pairs(hybrid_none, {"reranker": "bm25"}),
        "rerank_semantic_none_to_bm25": grid.pairs(
            {"retriever": "semantic", "reranker": "none"}, {"reranker": "bm25"}
        ),
        "semantic_to_hybrid": grid.pairs(
            {"retriever": "semantic", "reranker": "none"}, {"retriever": "hybrid"}
        ),
        "hybrid_to_keyword": grid.pairs(hybrid_none, {"retriever": "keyword"}),
        "grid_mean_regret": {m: grid.regrets(m) for m in (MRR, BUDGET_MRR)},
        "chunks_at_1024": {
            g: cells["recursive-1024/100", "hybrid", "none"]["chunks"]
            for g, cells in grid.groups.items()
        },
        "expected_new_rules": {
            "groups": expected,
            **{
                f"mean_{key}": mean(r[key] for r in expected.values())
                for name in ("", "_2000c")
                for key in (f"regret{name}", f"default_regret{name}", f"random_regret{name}")
            },
        },
        "todays_mean_regret": views(lambda h: h["recommended_summary"]["mean_regret"]),
        "default_mean_regret": views(lambda h: h["default_summary"]["mean_regret"]),
        "random_mean_regret": views(lambda h: h["default_summary"]["mean_regret_of_grid"]),
    }
    if all("bge" in {c["reranker"] for c in d["cells"]} for d in measured["groups"].values()):
        result["cross_encoder_minus_none_at_default"] = {
            g: s[DEFAULT, "bge"][MRR] - s[DEFAULT, "none"][MRR] for g, s in scores.items()
        }
    return result


async def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--cross-encoder", action="store_true", help="add bge-reranker-base")
    parser.add_argument("--embedder", action="append", choices=[HASH, BGE], help="default: both")
    parser.add_argument("--out", type=Path, default=ROOT / OUTPUT)
    parser.add_argument("--derive-only", action="store_true", help="recompute `derived` of --out")
    args = parser.parse_args(argv)

    if args.derive_only:
        document = json.loads(args.out.read_text(encoding="utf-8"))
        for embedder, entry in document["embedders"].items():
            document["embedders"][embedder] = summarise(embedder, entry["measured"])
        write(args.out, document)
        return

    base = load_sweep(ROOT / DEFAULT_SWEEP)
    cache = EmbeddingCache(ROOT / "bench/results/.cache")
    embedders: dict[str, Any] = {}
    for embedder in args.embedder or [HASH, BGE]:
        measured = await measure(base, embedder, args.cross_encoder, cache)
        embedders[embedder] = summarise(embedder, measured)
        print(f"{embedder}: done", file=sys.stderr)

    calibration_env = json.loads(
        (ROOT / "bench/results" / CALIBRATIONS[HASH] / report.RESULTS_JSON).read_text("utf-8")
    )["environment"]
    document = {
        "schema_version": 1,
        "kind": "r4_evidence",
        "metric": MRR,
        "in_sample": True,
        "environment": {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "git_sha": report.git_sha(),
            "measurement_revision": report.MEASUREMENT_REVISION,
            "omp_num_threads": os.environ.get("OMP_NUM_THREADS"),
            **{k: calibration_env[k] for k in ("corpus_sha256", "golden_sha256")},
        },
        "embedders": embedders,
    }
    write(args.out, document)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
