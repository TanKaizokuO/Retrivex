"""Sweep reports: `results.json` (schema_version 1) and `results.md`.

`results.json` holds the spec, the environment (providers, model ids, LLM provider, git sha,
timestamp, golden source counts) and one record per cell. `results.md` is a table sorted by
MRR@10, the best cell per metric and the Pareto front of MRR against estimated cost. Golden labels
are agent-curated, not human labels, and the report says so (decision D20, risk R4).
"""

from __future__ import annotations

import json
import platform
import subprocess
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from retrivex import __version__
from retrivex.bench.config import SCHEMA_VERSION
from retrivex.bench.sweep import MRR_K, NDCG_K, RECALL_K, SweepRun

RESULTS_JSON = "results.json"
RESULTS_MD = "results.md"
MRR_KEY = f"mrr@{MRR_K}"
# Fields that change between identical runs (timings, clock, repository state).
VOLATILE_CONFIG_KEYS = ("latency_ms",)
VOLATILE_TOP_KEYS = ("environment",)


def git_sha(cwd: Path | None = None) -> str:
    """The short commit hash of the working repository, or `unknown` outside a repository."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return out.stdout.strip() or "unknown"


def build_document(
    run: SweepRun,
    *,
    corpus: str,
    golden: str,
    now: datetime | None = None,
    sha: str | None = None,
) -> dict[str, Any]:
    """The `results.json` content for `run`."""
    stamp = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    return {
        "schema_version": SCHEMA_VERSION,
        "name": run.spec.name,
        "environment": {
            "generated_at": stamp,
            "git_sha": sha if sha is not None else git_sha(),
            "retrivex_version": __version__,
            "python": platform.python_version(),
            "embedding_providers": run.providers["embedding"],
            "embedding_models": list(run.spec.embedding_models),
            "llm_provider": run.providers["llm"]["provider"],
            "llm_model": run.providers["llm"]["model"],
            "corpus": corpus,
            "golden": golden,
            "documents": run.documents,
            "corpus_chars": run.corpus_chars,
            "golden_counts": run.golden_counts,
            "embedding_cache": {"hits": run.cache_hits, "misses": run.cache_misses},
            "label_source": "agent-curated (not human labels)",
        },
        "spec": run.spec.model_dump(mode="json"),
        "configs": [asdict(c) for c in run.configs],
    }


def deterministic_view(document: dict[str, Any]) -> dict[str, Any]:
    """`document` without timings, the clock and the cache counters: equal across identical runs."""
    view = {k: v for k, v in document.items() if k not in VOLATILE_TOP_KEYS}
    view["configs"] = [
        {k: v for k, v in c.items() if k not in VOLATILE_CONFIG_KEYS} for c in document["configs"]
    ]
    env = document["environment"]
    view["environment"] = {
        k: v for k, v in env.items() if k not in ("generated_at", "git_sha", "embedding_cache")
    }
    return view


def _ok(configs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in configs if c["status"] == "ok"]


def ranked(configs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Successful cells by MRR@10, best first (ties by nDCG@10, then id, so the order is stable)."""
    return sorted(
        _ok(configs),
        key=lambda c: (-c["metrics"][MRR_KEY], -c["metrics"][f"ndcg@{NDCG_K}"], c["id"]),
    )


def pareto_front(configs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cells not dominated on (MRR higher, cost lower). Cells without a cost are left out.

    A cell is dominated when another has MRR at least as high and cost at most as high, with one
    of the two strictly better. Cells with the same MRR and cost are all kept.
    """
    priced = [c for c in _ok(configs) if c["cost"].get("total_usd") is not None]
    front: list[dict[str, Any]] = []
    for c in priced:
        mrr, cost = c["metrics"][MRR_KEY], c["cost"]["total_usd"]
        dominated = any(
            o["metrics"][MRR_KEY] >= mrr
            and o["cost"]["total_usd"] <= cost
            and (o["metrics"][MRR_KEY] > mrr or o["cost"]["total_usd"] < cost)
            for o in priced
        )
        if not dominated:
            front.append(c)
    return sorted(front, key=lambda c: (c["cost"]["total_usd"], -c["metrics"][MRR_KEY], c["id"]))


def best_per_metric(configs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """For every metric the cell with the highest value (the first in `ranked` order on a tie)."""
    order = ranked(configs)
    if not order:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name in order[0]["metrics"]:
        out[name] = max(order, key=lambda c: c["metrics"][name])
    return out


def _usd(value: float | None) -> str:
    return "n/a" if value is None else f"${value:.4f}"


def _num(value: float | None, digits: int = 3) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def render_markdown(document: dict[str, Any]) -> str:
    """The human-readable report for a `results.json` document."""
    env = document["environment"]
    spec = document["spec"]
    configs: list[dict[str, Any]] = document["configs"]
    ks = spec["k_values"]
    counts = env["golden_counts"]
    n_ok = len(_ok(configs))
    embeddings = ", ".join(
        f"{m} ({p or 'unavailable'})" for m, p in env["embedding_providers"].items()
    )
    lines = [
        f"# Benchmark sweep: {document['name']}",
        "",
        f"- Cells: {len(configs)} ({n_ok} ok, {len(configs) - n_ok} failed)",
        f"- Documents: {len(env['documents'])} ({env['corpus_chars']:,} extracted characters)",
        f"- Golden set: {counts['total']} items ({counts['answerable']} answerable, "
        f"{counts['unanswerable']} unanswerable; {counts['curated']} curated, "
        f"{counts['synthetic']} synthetic). Labels are {env['label_source']}.",
        "- Relevance: a chunk is relevant when it overlaps an evidence span by at least 50% "
        "of the span.",
        f"- Embeddings: {embeddings}",
        f"- LLM provider: {env['llm_provider']} ({env['llm_model']}); LLM rerankers are only as "
        "good as it is.",
        f"- Seed {spec['seed']}, commit {env['git_sha']}, generated {env['generated_at']}.",
        "",
        "Metrics average the answerable items only; an item no chunk of a cell can satisfy counts "
        "as 0 (column `unreach.`). Unanswerable questions are scored apart: `unans. top-1` is the "
        "mean top-1 score of the final ranking (scores of different retrievers and rerankers are "
        "not on one scale). Latency is retrieval plus reranking per query, without the query "
        "embedding. Cost is the estimated ingest cost plus 1,000 queries; rerankers are priced at "
        "a flat $0.001 per query (cost model of P15), so offline cells are not what a real run "
        "costs.",
        "",
        "## Results sorted by MRR@10",
        "",
    ]
    head = [
        "#",
        "id",
        "chunker",
        "retriever",
        "reranker",
        *(f"hit@{k}" for k in ks),
        "MRR@10",
        "nDCG@10",
        "R@5",
        "p50 ms",
        "p95 ms",
        "chunks",
        "avg chars",
        "unreach.",
        "unans. top-1",
        "cost",
    ]
    lines.append("| " + " | ".join(head) + " |")
    lines.append("|" + "|".join("---" for _ in head) + "|")
    from retrivex.bench.config import RerankerSpec, RetrieverSpec, chunker_label
    from retrivex.chunking.base import ChunkConfig

    for rank, c in enumerate(ranked(configs), start=1):
        m = c["metrics"]
        row = [
            str(rank),
            f"`{c['id']}`",
            chunker_label(ChunkConfig.model_validate(c["chunker"])),
            RetrieverSpec.model_validate(c["retriever"]).label,
            RerankerSpec.model_validate(c["reranker"]).label,
            *(_num(m[f"hit@{k}"]) for k in ks),
            _num(m[MRR_KEY]),
            _num(m[f"ndcg@{NDCG_K}"]),
            _num(m[f"recall@{RECALL_K}"]),
            _num(c["latency_ms"]["p50"], 2),
            _num(c["latency_ms"]["p95"], 2),
            str(int(c["chunks"]["count"])),
            _num(c["chunks"]["avg_chars"], 0),
            str(c["quality"]["unreachable_items"]),
            _num(c["unanswerable"]["top1_score_mean"]),
            _usd(c["cost"]["total_usd"]),
        ]
        lines.append("| " + " | ".join(row) + " |")
    lines += ["", "## Best per metric", ""]
    for name, c in best_per_metric(configs).items():
        lines.append(f"- **{name}**: {c['metrics'][name]:.3f} by `{c['id']}` ({c['label']})")
    lines += ["", f"## Pareto front: MRR@{MRR_K} against estimated cost", ""]
    front = pareto_front(configs)
    if front:
        lines.append("| id | cell | MRR@10 | cost |")
        lines.append("|---|---|---|---|")
        for c in front:
            lines.append(
                f"| `{c['id']}` | {c['label']} | {c['metrics'][MRR_KEY]:.3f} | "
                f"{_usd(c['cost']['total_usd'])} |"
            )
    else:
        lines.append("No cell has an estimated cost.")
    best = ranked(configs)[:1]
    if best:
        lines += [
            "",
            f"## Best cell by group: `{best[0]['id']}`",
            "",
            "| group | items | hit@5 | MRR@10 |",
            "|---|---|---|---|",
        ]
        for group, g in best[0]["per_group"].items():
            lines.append(
                f"| {group} | {int(g['items'])} | {_num(g.get('hit@5'))} | {_num(g[MRR_KEY])} |"
            )
    failed = [c for c in configs if c["status"] != "ok"]
    if failed:
        lines += ["", "## Failed cells", ""]
        lines += [f"- `{c['id']}` {c['label']}: {c['error']}" for c in failed]
    lines.append("")
    return "\n".join(lines)


def write_report(document: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    """Write `results.json` and `results.md` into `out_dir` (created when missing)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / RESULTS_JSON
    md_path = out_dir / RESULTS_MD
    json_path.write_text(json.dumps(document, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(document), encoding="utf-8")
    return json_path, md_path
