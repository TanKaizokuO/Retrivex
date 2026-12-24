"""Sweep reports: `results.json` (schema_version 1) and `results.md`.

`results.json` holds the spec, the environment (providers, model ids, LLM provider, git sha,
timestamp, golden source counts) and one record per cell. `results.md` is a table sorted by
MRR@10, the best cell per metric and the Pareto front of MRR against estimated cost. The committed
golden labels are agent-curated, not human labels, and the report says so (decision D20, risk R4);
for a user's dataset it says what its items record.
"""

from __future__ import annotations

import json
import platform
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from retrivex import __version__
from retrivex.bench.config import SCHEMA_VERSION
from retrivex.bench.sweep import (
    BUDGET_CHARS,
    BUDGET_HIT,
    BUDGET_MRR,
    MRR_K,
    NDCG_K,
    RECALL_K,
    SweepRun,
)
from retrivex.chunking.base import DEFAULT_CHUNK_SIZE, DEFAULT_OVERLAP
from retrivex.retrieval.base import DEFAULT_FETCH_K

RESULTS_JSON = "results.json"
RESULTS_MD = "results.md"
MRR_KEY = f"mrr@{MRR_K}"
# How a cell is measured. Results of different revisions are not compared or reported together;
# a document without the key is revision 1.
MEASUREMENT_REVISION = 2
NO_VERDICT = "no verdict: no group could be measured completely"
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


# How the product names a user's dataset in a report (`services/evaluation_runs`).
DATASET_PREFIX = "dataset: "


def label_source(golden: str, counts: Mapping[str, int]) -> str:
    """Who wrote the labels. A user's dataset records it per item: `curated` ones were supplied
    with the dataset, `synthetic` ones were generated from the documents (by a model, or offline
    from templates). Other golden sets are the committed agent-curated one; the CLI overrides this
    for a golden set of its own (`bench.cli`)."""
    if not golden.startswith(DATASET_PREFIX):
        return "agent-curated (not human labels)"
    if not counts["synthetic"]:
        return "user-supplied"
    if not counts["curated"]:
        return "machine-generated from the documents (synthetic, not human labels)"
    return "partly user-supplied, partly machine-generated (synthetic)"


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
            "candidate_pool": run.spec.breadth,
            "golden_counts": run.golden_counts,
            "embedding_cache": {"hits": run.cache_hits, "misses": run.cache_misses},
            "label_source": label_source(golden, run.golden_counts),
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


def ranked(configs: list[dict[str, Any]], key: str = MRR_KEY) -> list[dict[str, Any]]:
    """Successful cells by `key` (MRR@10), best first (ties by nDCG@10, then id, so the order is
    stable)."""
    return sorted(
        _ok(configs),
        key=lambda c: (-c["metrics"][key], -c["metrics"][f"ndcg@{NDCG_K}"], c["id"]),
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
        "as 0 (column `unreach.`). `hit@2000c` and `MRR@2000c` read only the first "
        f"{BUDGET_CHARS:,} retrieved characters, so configurations with chunks of different sizes "
        "read the same amount of text. Unanswerable questions are scored apart: `unans. top-1` is "
        "the mean raw top-1 score (cosine for vector strategies, the keyword score for keyword "
        "search, the reranker's own score when reranked; scales differ, so compare within one "
        "only; n/a where the score is only a rank). Latency is retrieval plus reranking per "
        "query, without the query "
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
        "hit@2000c",
        "MRR@2000c",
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
            _num(m.get(BUDGET_HIT)),
            _num(m.get(BUDGET_MRR)),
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
            "| group | items | hit@5 | MRR@10 | hit@2000c | MRR@2000c |",
            "|---|---|---|---|---|---|",
        ]
        for group, g in best[0]["per_group"].items():
            lines.append(
                f"| {group} | {int(g['items'])} | {_num(g.get('hit@5'))} | {_num(g[MRR_KEY])} "
                f"| {_num(g.get(BUDGET_HIT))} | {_num(g.get(BUDGET_MRR))} |"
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


# -- calibration, contextual A/B and docs/benchmark-report.md (P22, P22b) -------------------------

ANTHROPIC_URL = "https://www.anthropic.com/engineering/contextual-retrieval"
# Fewer missed items than this in every baseline arm and an A/B difference is noise.
MIN_MISSED_ITEMS = 5
# A mean regret this close to a random cell's (in MRR@10) is not told apart from it.
CHANCE_MARGIN = 0.01
# The rules at each `rules_revision` (results without one are 1). 2 corrected the short-document
# modifier (P22b); 3 is R4, which replaced rules with what the benchmark supported.
RULE_LABELS = {1: "original", 2: "corrected", 3: "evidence-based"}
EVIDENCE_REVISION = 3


def _recommended(primaries: Mapping[str, Any]) -> str:
    c = primaries["chunking"]
    method = c["method"]
    if method == "contextual":
        method = f"contextual({c.get('base_method', 'recursive')})"
    return (
        f"{method} {c['chunk_size']}/{c['overlap']}, {primaries['retrieval']['strategy']}, "
        f"{primaries['reranking']['method']}"
    )


def _short_cell(label: str) -> str:
    """A cell label without the embedding model (every cell of these grids uses one)."""
    parts = label.split(" · ")
    return ", ".join([parts[0], *parts[2:]])


def _summary_row(name: str, summary: Mapping[str, Any]) -> str:
    n = summary["groups"]
    return (
        f"| {name} | {summary['top1']}/{n} | {summary['top1_unique']}/{n} | "
        f"{summary['top3']}/{n} | {summary['mean_regret']:.3f} | {summary['max_regret']:.3f} |"
    )


def _against_chance(regret: float, chance: float) -> str:
    if abs(regret - chance) <= CHANCE_MARGIN:
        return f"no different from chance ({regret:.3f})"
    return f"{'better' if regret < chance else 'worse'} than chance ({regret:.3f})"


def _missing(incomplete: Sequence[Mapping[str, str]], total: int) -> str:
    """Which groups the means leave out, or "" when they cover all of them."""
    if not incomplete:
        return ""
    names = "; ".join(f"{g['group']} ({g['reason']})" for g in incomplete)
    return f"{total - len(incomplete)} of {total} groups; missing: {names}"


def _failed_list(failed_cells: Sequence[Mapping[str, Any]]) -> list[str]:
    if not failed_cells:
        return []
    rows = [
        f"- **{c['group']}** ({c['scope']}) {_short_cell(c['label'])}: {c['error']}"
        for c in failed_cells
    ]
    return ["", "Failed cells:", "", *rows]


def _gaps(document: Mapping[str, Any], incomplete: Sequence[Mapping[str, str]]) -> list[str]:
    """What goes under a table of means: the groups left out and the cells that failed."""
    note = _missing(incomplete, len(document["groups"]))
    return [*(["", f"{note}."] if note else []), *_failed_list(document.get("failed_cells", []))]


def _complete(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The groups of a calibration document that its headline means cover."""
    left_out = {g["group"] for g in document["headline"].get("incomplete", [])}
    return [g for g in document["groups"] if g["group"] not in left_out]


def _cells_ran(view: Mapping[str, Any]) -> str:
    cells = view["cells"]
    ran = {name: g.get("ran", cells) for name, g in view["groups"].items()}
    if all(n == cells for n in ran.values()):
        return f"{cells} cells per group"
    counts = ", ".join(f"{name} {n}" for name, n in ran.items())
    return f"Cells that ran, of {cells} per group: {counts}"


def _full_grid_means(document: Mapping[str, Any], grids: str) -> list[str]:
    """The verdict sentence and summary table of a full grid (at least one complete group)."""
    summary, groups = document["summary"], document["groups"]
    n = summary["groups"]
    exact = document.get("recommended_summary")
    inexact = sum(1 for g in groups if not g["mapped"]["exact"])
    headline = (
        f"**The recommender picked the best config in {summary['top1']}/{n} groups and a top-3 "
        f"config in {summary['top3']}/{n}. Mean regret: {summary['mean_regret']:.3f} MRR@10 "
        f"(largest {summary['max_regret']:.3f}).** These figures use the grid cell nearest to "
        f"each recommendation; {inexact} of {len(groups)} recommendations had no exact cell in "
        "the grid."
    )
    if exact:
        headline += (
            f" Run exactly as recommended, it is best in {exact['top1']}/{exact['groups']} and "
            f"top-3 in {exact['top3']}/{exact['groups']}, with mean regret "
            f"{exact['mean_regret']:.3f}."
        )
    chance = summary["mean_regret_of_grid"]
    against = [f"the nearest cell is {_against_chance(summary['mean_regret'], chance)}"]
    if exact:
        against.append(
            "the exact recommendation is "
            f"{_against_chance(exact['mean_regret'], exact['mean_regret_of_grid'])}"
        )
    headline += (
        f" **Against a cell drawn at random from the grid (mean regret {chance:.3f}), "
        f"{' and '.join(against)}.**"
    )
    lines = [
        f"{headline} {grids}",
        "",
        "Rank is 1 + the number of cells with a strictly higher MRR@10, so tied cells share a "
        'rank; "best, untied" counts only groups where no other cell matches the recommended '
        "one.",
        "",
        "| choice | best (ties count) | best, untied | top-3 | mean regret | max regret |",
        "|---|---|---|---|---|---|",
        _summary_row("Recommender, nearest grid cell", summary),
    ]
    if exact:
        lines.append(_summary_row("Recommender, exactly as recommended", exact))
    if document.get("default_summary"):
        lines.append(
            _summary_row(
                "Fixed default: recursive 512/50, hybrid, no reranker", document["default_summary"]
            )
        )
    if document.get("whole_corpus_summary"):
        whole = document["whole_corpus_summary"]
        lines.append(_summary_row("Recommender, whole-corpus index", whole))
    lines += [
        "",
        f"Chance baseline: a cell drawn at random from the grid would be expected to be best in "
        f"{summary['expected_top1_by_chance']:.2f} of {n} groups and top-3 in "
        f"{summary['expected_top3_by_chance']:.2f}, with mean regret "
        f"{summary['mean_regret_of_grid']:.3f}. The whole-corpus row searches the same questions "
        "against all documents (a sensitivity check, not the headline).",
    ]
    return lines


def calibration_tables(document: Mapping[str, Any]) -> list[str]:
    """The headline and per-group tables of a calibration document."""
    summary, groups = document["summary"], document["groups"]
    ran = {g["group"]: sum(1 for c in g["cells"] if c["status"] == "ok") for g in groups}
    if len(set(ran.values())) == 1:
        grids = f"Each group has its own grid of {next(iter(ran.values()))} cells."
    else:
        counts = ", ".join(f"{name} {n}" for name, n in ran.items())
        grids = f"Each group has its own grid; cells that ran: {counts}."
    gaps = _gaps(document, document.get("incomplete", []))
    if summary is None:
        lines = [f"**{NO_VERDICT.capitalize()}.** {grids}", *gaps]
    else:
        lines = [*_full_grid_means(document, grids), *gaps]
    lines += [
        "",
        "### By group",
        "",
        "| group | questions | recommended (chunking, retriever, reranker) | measured cell | exact "
        "| MRR@10 | best MRR@10 | regret | rank | tied with it | cells at best |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for g in groups:
        r, mapped = g["result"], g["mapped"]
        start = (
            f"| {g['group']} | {g['golden_counts']['answerable']} | "
            f"{_recommended(g['recommendation']['primaries'])} | {_short_cell(mapped['label'])} | "
            f"{'yes' if mapped['exact'] else 'no'} | "
        )
        if r is None:
            lines.append(start + "not measured | | | | | |")
            continue
        lines.append(
            start + f"{r['mrr']:.3f} | {r['best_mrr']:.3f} | "
            f"{r['regret']:.3f} | {r['rank']}/{r['cells']} | {r['tied_with_recommended']} | "
            f"{r['best_count']} |"
        )
    lines += [
        "",
        "### The recommendation run exactly as recommended",
        "",
        "Ranked among the grid cells plus itself. (`measured` in the recommend API ranks it "
        "without the stubbed cells, as the headline does.)",
        "",
        "| group | configuration | MRR@10 | best MRR@10 | regret | rank |",
        "|---|---|---|---|---|---|",
    ]
    for g in groups:
        r, label = g["recommended_result"], _short_cell(g["recommended_cell"]["label"])
        if r is None:
            lines.append(f"| {g['group']} | {label} | failed to run | | | |")
            continue
        lines.append(
            f"| {g['group']} | {label} | {r['mrr']:.3f} | {r['best_mrr']:.3f} | "
            f"{r['regret']:.3f} | {r['rank']}/{r['cells']} |"
        )
    lines += ["", "### Best cells by group (up to three of the tied ones)", ""]
    for g in groups:
        r = g["result"]
        if r is None:
            lines.append(f"- **{g['group']}**: not measured")
            continue
        best = "; ".join(_short_cell(label) for label in r["best_labels"])
        lines.append(f"- **{g['group']}** ({r['best_count']} at best): {best}")
    lines += ["", "### Where the grid could not measure the recommendation exactly", ""]
    missing = [
        f"- **{g['group']}**, {m['stage']}: recommended `{m['recommended']}`, measured "
        f"`{m['measured']}`"
        for g in groups
        for m in g["mapped"]["mismatches"]
    ]
    lines += missing or ["- No primary choice differed from its measured cell."]
    extras = [
        f"- **{g['group']}**: "
        + "; ".join(
            f"{stage}: {', '.join(ids)}"
            for stage, ids in g["recommendation"]["augmentations_not_measured"].items()
        )
        for g in groups
        if g["recommendation"]["augmentations_not_measured"]
    ]
    if extras:
        lines += [
            "",
            "Recommended augmentations are not part of the grid, so none of them was measured:",
            "",
            *extras,
        ]
    return lines


def _pct(value: float | None) -> str:
    return "n/a (baseline never fails)" if value is None else f"{value:+.0%}"


def ab_tables(document: Mapping[str, Any]) -> list[str]:
    """The arm-by-arm comparison of a contextual A/B document."""
    comparison, env, spec = document["comparison"], document["environment"], document["spec"]
    arms = comparison["arms"]
    items = arms[0]["items"]
    chunks = int(arms[0]["baseline"]["chunks"])
    chance = min(1.0, 20 / chunks)
    weak = [a for a in arms if a["baseline"]["missed_items@20"] < MIN_MISSED_ITEMS]
    if len(weak) == len(arms):
        verdict = "**This A/B cannot discriminate.** Every baseline arm"
    else:
        verdict = f"**{len(weak)} of {len(arms)} arms cannot discriminate.** Each of those"
    verdict += (
        f" misses fewer than {MIN_MISSED_ITEMS} of {items} questions at 20 without context "
        "(marked †), so one or two questions swing the relative figure widely. The index has "
        f"{chunks} chunks and the top 20 is {chance:.0%} of it. No significance test was run; no "
        "figure here establishes that contextual chunking helps or hurts."
    )
    lines = [
        verdict,
        "",
        f"{items} answerable questions, {len(env['documents'])} documents. Relative reduction is "
        "positive when contextual chunking fails less; recall@5 and MRR@10 are shown because they "
        "have more room to move than recall@20.",
        "",
        "| retriever | reranker | failure@20 plain | failure@20 contextual | relative reduction "
        "| questions missed@20 plain → contextual | recall@5 plain → contextual "
        "| MRR@10 plain → contextual |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for a in arms:
        b, c = a["baseline"], a["contextual"]
        mark = " †" if b["missed_items@20"] < MIN_MISSED_ITEMS else ""
        lines.append(
            f"| {a['retriever']} | {a['reranker']}{mark} | {b['failure_rate@20']:.1%} | "
            f"{c['failure_rate@20']:.1%} | {_pct(a['relative_reduction'])} | "
            f"{b['missed_items@20']:.1f} → {c['missed_items@20']:.1f} | "
            f"{b['recall@5']:.3f} → {c['recall@5']:.3f} | {b['mrr@10']:.3f} → {c['mrr@10']:.3f} |"
        )
    hybrid = [a for a in arms if a["retriever"].startswith("hybrid")]
    if hybrid:
        lines += [
            "",
            "### Failure@20 by group (hybrid arms)",
            "",
            "| group | questions | reranker | plain | contextual |",
            "|---|---|---|---|---|",
        ]
        for a in hybrid:
            for group, g in a["groups"].items():
                lines.append(
                    f"| {group} | {g['items']} | {a['reranker']} | "
                    f"{g['baseline_failure@20']:.1%} | {g['contextual_failure@20']:.1%} |"
                )

    def measured(reranker: str) -> str:
        for a in hybrid:
            if a["reranker"] == reranker:
                return (
                    f"{_pct(a['relative_reduction'])} ({a['baseline']['failure_rate@20']:.1%} → "
                    f"{a['contextual']['failure_rate@20']:.1%}; "
                    f"{a['baseline']['missed_items@20']:.1f} → "
                    f"{a['contextual']['missed_items@20']:.1f} of {items} questions)"
                )
        return "not run"

    sources = ", ".join(f"{k}: {v}" for k, v in comparison["context_sources"].items())
    model, provider = next(iter(env["embedding_providers"].items()))
    embedder = (
        "a hash, not a semantic model"
        if provider == "retrivex"
        else f"`{model}`, run on this machine"
    )
    lines += [
        "",
        "### Next to Anthropic's published reductions",
        "",
        "| setup | Anthropic (failure@20 reduction) | this run |",
        "|---|---|---|",
        f"| contextual embeddings + contextual BM25 | 49% (5.7% → 2.9%) | {measured('none')} |",
        f"| the same plus reranking | 67% (5.7% → 1.9%) | {measured('bm25')} |",
        "",
        f"This is context, not a replication ([source]({ANTHROPIC_URL})). The offline context is "
        "deterministic (document title, heading path and the section's first sentence), not "
        f"written by an LLM (chunk context sources: {sources}). The embedder is {embedder}. "
        "The reranker is BM25 and scores the text the retriever indexed, context included. "
        f"It receives {spec['candidates']} candidates, not 150.",
    ]
    return lines


def _embedder(document: Mapping[str, Any]) -> tuple[str, str]:
    """(model, provider) of a result document."""
    model, provider = next(iter(document["environment"]["embedding_providers"].items()))
    return str(model), str(provider)


def _revision(document: Mapping[str, Any]) -> int:
    return int(document.get("rules_revision", 1))


def _current(documents: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The latest document per (embedder, rules revision): real embedders first, then the newest
    rules."""
    latest: dict[tuple[str, int], Mapping[str, Any]] = {}
    for d in sorted(documents, key=lambda d: d["environment"]["generated_at"]):
        latest[(_embedder(d)[0], _revision(d))] = d
    return sorted(
        latest.values(),
        key=lambda d: (_embedder(d)[1] == "retrivex", _embedder(d)[0], -_revision(d)),
    )


def _against(regret: float, other: float) -> str:
    if abs(regret - other) <= CHANCE_MARGIN:
        return "is no different from"
    return "beats" if regret < other else "does worse than"


def _headline_rows(view: Mapping[str, Any], prefix: str = "") -> list[str]:
    """One row per choice over the headline grid; `prefix` is the leading table cells."""
    rows: list[str] = []
    for name, key in (
        ("Recommender, exactly as recommended", "recommended_summary"),
        ("Recommender, nearest grid cell", "summary"),
        ("Fixed default: recursive 512/50, hybrid, no reranker", "default_summary"),
    ):
        x = view[key]
        if x:
            n = x["groups"]
            rows.append(
                f"{prefix}| {name} | {x['top1']}/{n} | {x['top3']}/{n} | "
                f"{x['mean_regret']:.3f} | {x['max_regret']:.3f} |"
            )
    x = view["summary"]
    if x is None:
        return [*rows, f"{prefix}| {NO_VERDICT} | | | | |"]
    n = x["groups"]
    rows.append(
        f"{prefix}| Random grid cell (expected) | {x['expected_top1_by_chance']:.2f}/{n} | "
        f"{x['expected_top3_by_chance']:.2f}/{n} | {x['mean_regret_of_grid']:.3f} | n/a |"
    )
    return rows


def _at(result: Mapping[str, Any] | None) -> str:
    if result is None:
        return "not measured"
    return f"{result['mrr']:.3f} ({result['rank']}/{result['cells']})"


def _best_of(result: Mapping[str, Any] | None) -> str:
    """The "best" and "cells at best" columns."""
    return "n/a | n/a" if result is None else f"{result['best_mrr']:.3f} | {result['best_count']}"


def _group_rows(document: Mapping[str, Any]) -> list[str]:
    view = document["headline"]
    lines = [
        "| group | recommended (chunking, retriever, reranker) | exact: MRR@10 (rank) "
        "| nearest cell: MRR@10 (rank) | fixed default: MRR@10 (rank) | best MRR@10 "
        "| cells at best |",
        "|---|---|---|---|---|---|---|",
    ]
    for g in document["groups"]:
        h = view["groups"][g["group"]]
        lines.append(
            f"| {g['group']} | {_recommended(g['recommendation']['primaries'])} | "
            f"{_at(h['recommended_result'])} | {_at(h['result'])} | {_at(h['default_result'])} | "
            f"{_best_of(h['result'])} |"
        )
    return lines


def _budget_group_rows(document: Mapping[str, Any]) -> list[str]:
    """The group table again, by MRR within the equal character budget."""
    view = document["headline"]["budget"]
    lines = [
        f"The same choices by MRR within {BUDGET_CHARS:,} retrieved characters (the recommended "
        "and default chunk sizes differ, so compare these as well):",
        "",
        "| group | exact: MRR@2000c (rank) | nearest cell (rank) | fixed default (rank) "
        "| best MRR@2000c | cells at best |",
        "|---|---|---|---|---|---|",
    ]
    for name, h in view["groups"].items():
        lines.append(
            f"| {name} | {_at(h['recommended_result'])} | {_at(h['result'])} | "
            f"{_at(h['default_result'])} | {_best_of(h['result'])} |"
        )
    return lines


def _budget_summary_rows(view: Mapping[str, Any], prefix: str = "") -> list[str]:
    return _headline_rows(view["budget"], prefix)


def headline_tables(document: Mapping[str, Any]) -> list[str]:
    """The summary and per-group tables of one run over the headline grid."""
    view = document["headline"]
    left_out = ", ".join(f"`{r}`" for r in view["excluded_rerankers"]) or "no"
    lines = [
        f"{_cells_ran(view)} ({left_out} reranker cells left out).",
        "",
        "| choice | best (ties count) | top-3 | mean regret | max regret |",
        "|---|---|---|---|---|",
        *_headline_rows(view),
        *_gaps(document, view.get("incomplete", [])),
        "",
        *_group_rows(document),
        "",
        f"By MRR within {BUDGET_CHARS:,} retrieved characters:",
        "",
        "| choice | best (ties count) | top-3 | mean regret | max regret |",
        "|---|---|---|---|---|",
        *_budget_summary_rows(view),
        "",
        *_budget_group_rows(document),
    ]
    best = [
        f"- **{name}**: "
        + (
            "; ".join(_short_cell(x) for x in h["result"]["best_labels"])
            if h["result"]
            else "not measured"
        )
        for name, h in view["groups"].items()
    ]
    return [*lines, "", "Best cells (up to three of the tied ones):", "", *best]


def _is_default(primaries: Mapping[str, Any]) -> bool:
    """Whether a recommendation's primary choices are the fixed default."""
    c = primaries["chunking"]
    return (
        (c["method"], c["chunk_size"], c["overlap"])
        == ("recursive", DEFAULT_CHUNK_SIZE, DEFAULT_OVERLAP)
        and primaries["retrieval"]["strategy"] == "hybrid"
        and primaries["reranking"]["method"] == "none"
    )


def _defaults_picked(document: Mapping[str, Any]) -> str:
    """ "3 of 4 groups": where the recommendation is the fixed default itself."""
    groups = _complete(document)
    return f"{len(groups) - len(_not_default(document))} of {len(groups)} groups"


def _not_default(document: Mapping[str, Any]) -> list[str]:
    """The groups whose recommendation is something else than the fixed default."""
    return [
        str(g["group"])
        for g in _complete(document)
        if not _is_default(g["recommendation"]["primaries"])
    ]


def _chosen_on_these(document: Mapping[str, Any]) -> bool:
    """Whether the rules were chosen on the numbers this document holds."""
    return _revision(document) >= EVIDENCE_REVISION and _in_sample(document)


def _direction(before: float, after: float) -> str:
    if abs(after - before) <= 1e-9:
        return "unchanged"
    return "better" if after < before else "worse"


def _exact(document: Mapping[str, Any]) -> Mapping[str, Any] | None:
    view = document["headline"]
    summary: Mapping[str, Any] | None = view["recommended_summary"] or view["summary"]
    return summary


def _evidence_verdict(document: Mapping[str, Any], before: Mapping[str, Any] | None) -> str:
    """The verdict for rules chosen on the same numbers: what was picked, never a win."""
    view, model = document["headline"], _embedder(document)[0]
    grid, default, main = view["summary"], view["default_summary"], _exact(document)
    assert grid is not None and main is not None
    n = main["groups"]
    numbers = f"recommender {main['mean_regret']:.3f}"
    if default:
        numbers += f", fixed default {default['mean_regret']:.3f}"
    numbers += f", random grid cell {grid['mean_regret_of_grid']:.3f}"
    text = (
        f"**With `{model}` embeddings and the {RULE_LABELS[_revision(document)]} rules, the "
        f"recommendation is the fixed default itself in {_defaults_picked(document)}. The rules "
        "were chosen on these same numbers, so they do not show that the recommender beats the "
        f"default.** Mean regret in MRR@10, lower is better: {numbers}."
    )
    others = _not_default(document)
    if others and len(others) < len(_complete(document)):
        text += (
            " Where it is the default it scores the same as the default, so the whole difference "
            f"between the two comes from: {', '.join(others)}."
        )
    if before and (previous := _exact(before)):
        text += (
            f" With the {RULE_LABELS[_revision(before)]} rules the recommender's was "
            f"{previous['mean_regret']:.3f}."
        )
    text += (
        f" It picks the best config in {main['top1']}/{n} groups (chance "
        f"{main['expected_top1_by_chance']:.2f}) and a top-3 config in {main['top3']}/{n} (chance "
        f"{main['expected_top3_by_chance']:.2f})."
    )
    if missing := _missing(view.get("incomplete", []), len(document["groups"])):
        text += f" These means cover {missing}."
    return text + (
        f" With {n} groups and no significance test, this describes these numbers and nothing "
        "wider. See the section on the R4 rules below."
    )


def _verdict(document: Mapping[str, Any], before: Mapping[str, Any] | None = None) -> str:
    view, model = document["headline"], _embedder(document)[0]
    grid, default = view["summary"], view["default_summary"]
    missing = _missing(view.get("incomplete", []), len(document["groups"]))
    if grid is None:
        return (
            f"**With `{model}` embeddings and the {RULE_LABELS[_revision(document)]} rules: "
            f"{NO_VERDICT}.** {missing}."
        )
    if _chosen_on_these(document):
        return _evidence_verdict(document, before)
    main = view["recommended_summary"] or grid
    how = "run exactly as recommended" if view["recommended_summary"] else "as the nearest cell"
    chance = grid["mean_regret_of_grid"]
    text = (
        f"**With `{model}` embeddings and the {RULE_LABELS[_revision(document)]} rules, the "
        f"recommender {how} {_against(main['mean_regret'], chance)} a random grid cell"
    )
    numbers = f"recommender {main['mean_regret']:.3f}, random {chance:.3f}"
    if default:
        text += f" and {_against(main['mean_regret'], default['mean_regret'])} the fixed default"
        numbers += f", fixed default {default['mean_regret']:.3f}"
    n = main["groups"]
    text += (
        f".** Mean regret in MRR@10: {numbers}. It picks the best config in {main['top1']}/{n} "
        f"groups (chance {main['expected_top1_by_chance']:.2f}) and a top-3 config in "
        f"{main['top3']}/{n} (chance {main['expected_top3_by_chance']:.2f})."
    )
    if view["recommended_summary"]:
        nearest = grid["mean_regret"]
        text += (
            f" The grid cell nearest to each recommendation (mean regret {nearest:.3f}) "
            f"{_against(nearest, chance)} a random cell"
        )
        if default:
            text += f" and {_against(nearest, default['mean_regret'])} the fixed default"
        text += "."
    if missing:
        text += f" These means cover {missing}."
    return text + (
        f" A difference of {CHANCE_MARGIN} or less counts as no difference. With {n} groups and no "
        "significance test, this describes these numbers and nothing wider."
    )


def _also(document: Mapping[str, Any], before: Mapping[str, Any] | None = None) -> str:
    """One line on another embedder's run of the same rules."""
    view = document["headline"]
    missing = _missing(view.get("incomplete", []), len(document["groups"]))
    main = view["recommended_summary"] or view["summary"]
    if main is None:
        return (
            f"With `{_embedder(document)[0]}` the {RULE_LABELS[_revision(document)]} rules have "
            f"{NO_VERDICT} ({missing})."
        )
    chance = view["summary"]["mean_regret_of_grid"]
    default = view["default_summary"]
    if _chosen_on_these(document):
        text = (
            f"With `{_embedder(document)[0]}` the {RULE_LABELS[_revision(document)]} rules give a "
            f"mean regret of {main['mean_regret']:.3f}"
        )
        if before and (previous := _exact(before)):
            text += (
                f" ({previous['mean_regret']:.3f} with the {RULE_LABELS[_revision(before)]} rules: "
                f"{_direction(previous['mean_regret'], main['mean_regret'])})"
            )
        text += f"; a random cell's is {chance:.3f}"
        if default:
            text += f" and the fixed default's {default['mean_regret']:.3f}"
        return f"{text}{'; over ' + missing if missing else ''}."
    text = (
        f"With `{_embedder(document)[0]}` the {RULE_LABELS[_revision(document)]} rules "
        f"give a recommendation that {_against(main['mean_regret'], chance)} a random cell"
    )
    numbers = f"{main['mean_regret']:.3f} against {chance:.3f}"
    if default:
        text += f" and {_against(main['mean_regret'], default['mean_regret'])} the fixed default"
        numbers += f" and {default['mean_regret']:.3f}"
    return f"{text} ({numbers}{'; over ' + missing if missing else ''})."


def _summary_of_runs(documents: Sequence[Mapping[str, Any]], *, budget: bool = False) -> list[str]:
    lines = [
        "| embedder | rules | choice | best (ties count) | top-3 | mean regret | max regret |",
        "|---|---|---|---|---|---|---|",
    ]
    for d in documents:
        prefix = f"| `{_embedder(d)[0]}` | {RULE_LABELS[_revision(d)]} "
        view = d["headline"]["budget"] if budget else d["headline"]
        lines += _headline_rows(view, prefix)
    for d in documents:
        if gaps := _gaps(d, d["headline"].get("incomplete", [])):
            label = f"`{_embedder(d)[0]}`, {RULE_LABELS[_revision(d)]} rules:"
            lines += ["", label, *gaps]
    return lines


# -- what changed, product parity, chunk sizes, MMR (review of 2026-12-23) ------------------------

# Published before the review fixes, at commit 8206876: (embedder, recommender, random, fixed
# default), mean regret in MRR@10 with the recommendation run exactly as recommended.
EARLIER_HEADLINE = (
    ("BAAI/bge-small-en-v1.5", 0.115, 0.104, 0.044),
    ("retrivex-hash-384", 0.095, 0.134, 0.162),
)
# Published before the second review, at commit eddb257 (measurement revision 1), per embedder.
# `grid` is hybrid without a reranker over the per-group indexes, `corpus` the same over the
# whole-corpus sweep (the hash only), `ab_*` the two arms of the contextual A/B.
BEFORE_SECOND_REVIEW: dict[str, dict[str, float]] = {
    "BAAI/bge-small-en-v1.5": {
        "exact": 0.115,
        "nearest": 0.128,
        "random": 0.104,
        "default": 0.044,
        "grid": 0.884,
        "ab_plain": 0.876,
        "ab_contextual": 0.797,
        "ab_plain_failure": 0.013,
        "ab_contextual_failure": 0.000,
    },
    "retrivex-hash-384": {
        "exact": 0.095,
        "nearest": 0.108,
        "random": 0.134,
        "default": 0.162,
        "grid": 0.788,
        "corpus": 0.654,
        "ab_plain": 0.670,
        "ab_contextual": 0.698,
        "ab_plain_failure": 0.093,
        "ab_contextual_failure": 0.060,
    },
}
SECOND_REVIEW_FIGURES = (
    ("exact", "Mean regret: recommender, exactly as recommended"),
    ("nearest", "Mean regret: recommender, nearest grid cell"),
    ("random", "Mean regret: random grid cell"),
    ("default", "Mean regret: fixed default"),
    ("grid", "Hybrid without a reranker, MRR@10: per-group indexes"),
    ("corpus", "Hybrid without a reranker, MRR@10: whole corpus, mean of the chunkers"),
    ("ab_plain", "Hybrid without a reranker, MRR@10: A/B, plain chunks"),
    ("ab_contextual", "Hybrid without a reranker, MRR@10: A/B, contextual chunks"),
    ("ab_plain_failure", "Hybrid without a reranker, failure@20: A/B, plain chunks"),
    ("ab_contextual_failure", "Hybrid without a reranker, failure@20: A/B, contextual chunks"),
)


def _measurement(document: Mapping[str, Any]) -> int:
    return int(document["environment"].get("measurement_revision", 1))


def _hybrid_unreranked(cells: Sequence[Mapping[str, Any]]) -> list[float]:
    """MRR@10 of the hybrid cells without a reranker among slim calibration cells."""
    scores = []
    for c in cells:
        _, _, retriever, reranker = str(c["label"]).split(" · ")
        if c["status"] == "ok" and retriever.startswith("hybrid") and reranker == "none":
            scores.append(float(c["metrics"][MRR_KEY]))
    return scores


def _second_review_now(
    calibrations: Sequence[Mapping[str, Any]],
    abs_: Sequence[Mapping[str, Any]],
    sweeps: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, float]]:
    """The figures of `BEFORE_SECOND_REVIEW` as these documents have them (revision 2 on)."""
    now: dict[str, dict[str, float]] = {}
    # The review's "after" is under the same rules as its "before": revision 2 where there is one.
    same_rules = {_embedder(d)[0] for d in calibrations if _revision(d) == 2}
    for d in calibrations:
        if _measurement(d) < 2 or (_embedder(d)[0] in same_rules and _revision(d) != 2):
            continue
        figures = now.setdefault(_embedder(d)[0], {})
        view = d["headline"]
        for key, summary, value in (
            ("exact", "recommended_summary", "mean_regret"),
            ("nearest", "summary", "mean_regret"),
            ("random", "summary", "mean_regret_of_grid"),
            ("default", "default_summary", "mean_regret"),
        ):
            if view[summary]:
                figures[key] = view[summary][value]
        weighted = [
            (score, float(g["golden_counts"]["answerable"]))
            for g in _complete(d)
            for score in _hybrid_unreranked(g["cells"])
        ]
        if weighted:
            figures["grid"] = sum(s * w for s, w in weighted) / sum(w for _, w in weighted)
    for d in sweeps:
        if _measurement(d) < 2:
            continue
        cells = [
            c
            for c in d["configs"]
            if c["retriever"]["name"] == "hybrid" and c["reranker"]["name"] == "none"
        ]
        if cells and all(c["status"] == "ok" for c in cells):
            mean_mrr = sum(c["metrics"][MRR_KEY] for c in cells) / len(cells)
            now.setdefault(_embedder(d)[0], {})["corpus"] = mean_mrr
    for d in abs_:
        if _measurement(d) < 2:
            continue
        for arm in d["comparison"]["arms"]:
            if not arm["retriever"].startswith("hybrid") or arm["reranker"] != "none":
                continue
            figures = now.setdefault(_embedder(d)[0], {})
            for key, side in (("ab_plain", "baseline"), ("ab_contextual", "contextual")):
                figures[key] = arm[side]["mrr@10"]
                figures[f"{key}_failure"] = arm[side]["failure_rate@20"]
    return now


def _nothing_failed(documents: Sequence[Mapping[str, Any]]) -> bool:
    """Whether no document records a failed cell, a failed or degraded query or a group left out
    of its means."""
    cells: list[Mapping[str, Any]] = []
    for d in documents:
        if d.get("failed_cells") or d.get("incomplete") or d.get("headline", {}).get("incomplete"):
            return False
        cells += d.get("configs", [])
        for g in d.get("groups", []):
            cells += [*g["cells"], g["recommended_cell"]]
    return all(
        c["status"] == "ok"
        and not c.get("quality", {}).get("failed_queries")
        and not c.get("quality", {}).get("degraded_queries")
        for c in cells
    )


def _second_review(
    calibrations: Sequence[Mapping[str, Any]],
    abs_: Sequence[Mapping[str, Any]],
    sweeps: Sequence[Mapping[str, Any]],
) -> list[str]:
    now = _second_review_now(calibrations, abs_, sweeps)
    if not now:
        return []
    rows: list[str] = []
    for model, after in now.items():
        before = BEFORE_SECOND_REVIEW.get(model, {})
        for key, name in SECOND_REVIEW_FIGURES:
            if key in before and key in after:
                form = ".1%" if key.endswith("_failure") else ".3f"
                rows.append(f"| `{model}` | {name} | {before[key]:{form}} | {after[key]:{form}} |")
    relabelled = (
        [
            "",
            "A later correction also moved the contextual-chunk figures (A/B): a chunk whose "
            "overlap began before a heading was labelled, in the context that is embedded and "
            'indexed, with the section before the heading (26 of the 66 chunks). The "after" '
            "values of the contextual rows include both corrections; plain chunks are not "
            "affected.",
        ]
        if any("ab_contextual" in after for after in now.values())
        else []
    )
    errors = (
        "A failed query, a question that does not fit the corpus and a group missing from a mean "
        "are now errors or are named."
    )
    if _nothing_failed([*calibrations, *abs_, *sweeps]):
        errors += " None had occurred in the published runs."
    return [
        "",
        "### Second review",
        "",
        "A second review (of commit eddb257) found that the candidate pool depended on the number "
        "of results asked for. In the default sweep each search leg fetched 20 candidates without "
        "a reranker and 40 with one, and the product fetched 10. The hybrid score is a min-max "
        "over that pool, so the measured effect of a reranker included a pool effect, and the "
        "product's top 5 differed from the benchmark's first 5 in 29 of 75 questions (hybrid, "
        "hash embedder, recursive 512/50). Both now use one rule: each leg of semantic, keyword, "
        "hybrid and metadata-filter search fetches `max(40, fetch_k, 2 * top_k)` candidates, and "
        "every cell of a sweep gets the same breadth (40 in the default grid, 80 in the A/B). "
        "The rule was chosen for that consistency, not for the score.",
        "",
        "The same review found that the unanswerable top-1 figure (`unans. top-1` in the sweep "
        "tables) was the best score anywhere in the list, not the first result's. It now reads "
        "the first result; no other metric uses it.",
        "",
        errors,
        *relabelled,
        "",
        "Before (commit eddb257) and after, with the same rules (the corrected ones, revision 2), "
        "corpus, questions and grid. "
        "Regret and failure@20: lower is better. MRR@10: higher is better.",
        "",
        "| embedder | figure | before | after |",
        "|---|---|---|---|",
        *rows,
    ]


def _what_changed(
    calibrations: Sequence[Mapping[str, Any]],
    abs_: Sequence[Mapping[str, Any]],
    sweeps: Sequence[Mapping[str, Any]],
) -> list[str]:
    rows = [f"| `{m}` | {a:.3f} | {b:.3f} | {c:.3f} |" for m, a, b, c in EARLIER_HEADLINE]
    pool = calibrations[0]["environment"].get("candidate_pool") if calibrations else None
    breadth = f" ({pool} here)" if pool else ""
    return [
        "## What was wrong with the earlier numbers",
        "",
        "A review of the code behind the previously published results (commit 8206876) found "
        "these faults. All were fixed and every result was regenerated after that review, with "
        "the recommender rules, golden set, corpus and grid unchanged.",
        "",
        "- **The benchmark did not describe the product's keyword search.** Postgres required "
        "every word of the question (`websearch_to_tsquery`); the in-memory BM25 of the "
        "benchmark accepts any. Measured before the fix, on the 75 answerable questions (chunks "
        "of 512/50): keyword MRR@10 0.260 on Postgres against 0.784 in memory, with no result at "
        "all for 52 questions; hybrid 0.615 against 0.671 (hash) and 0.842 against 0.869 (bge). "
        "The product now matches any term; the current figures are below.",
        "- **MMR with a reranker was plain semantic search.** MMR chose 20 of 20 candidates. It "
        f"now chooses from the same number of candidates in every cell of a sweep{breadth}, where "
        "the index has them.",
        "- **A fixed k favours large chunks**, which read more text. Hit rate and MRR within "
        f"{BUDGET_CHARS:,} retrieved characters are now shown beside the MRR@10 figures.",
        "- **The unanswerable top-1 score was 1.0 by construction** (min-max scaling). It is now "
        "the raw score, and left out where the score is only a rank.",
        "- **nDCG's ideal ignored parent and sentence windows**, which could score a hit as 0.",
        "- **Rerankers did not see the context** of contextual chunks, though retrieval did.",
        "- Two reply parsers misread a count in a sentence and a verdict in bold.",
        "",
        "Most of these do not touch the cells the recommender was then measured with (hybrid with "
        "a BM25 rerank over plain chunks, searched in memory), so its own figures were not "
        "expected to move; the random-cell baseline can move through the MMR cells.",
        "",
        "Headline figures published before these fixes (mean regret in MRR@10, lower is better):",
        "",
        "| embedder | recommender | random cell | fixed default |",
        "|---|---|---|---|",
        *rows,
        "",
        'The "corrected" rules are those of P22b: the short-document modifier no longer shrinks '
        "a `code_aware` chunk. That correction was prompted by a result for the code group on "
        "this same corpus, so it is not independently tested. Results from before it are in git "
        "history and `docs/build-log.md`.",
        *_second_review(calibrations, abs_, sweeps),
    ]


def _rerank_effect(document: Mapping[str, Any]) -> list[str]:
    """What the recommended reranker (BM25) does to each retriever, and what the recommendation
    would score without it. A diagnostic read from the stored cells: no rule is changed."""
    view = document["headline"]
    pairs: dict[str, list[tuple[float, float, float]]] = {}  # retriever: (without, with, weight)
    with_it: list[float] = []
    without_it: list[float] = []
    for g in _complete(document):
        scores = {str(c["label"]): c["metrics"][MRR_KEY] for c in g["cells"] if c["status"] == "ok"}
        weight = float(g["golden_counts"]["answerable"])
        for label, score in scores.items():
            head, _, reranker = label.rpartition(" · ")
            if reranker == "bm25" and f"{head} · none" in scores:
                retriever = head.split(" · ")[-1]
                pairs.setdefault(retriever, []).append((scores[f"{head} · none"], score, weight))
        cell = view["groups"][g["group"]]
        head, _, reranker = str(cell["mapped"]["label"]).rpartition(" · ")
        if reranker == "bm25" and f"{head} · none" in scores:
            best = cell["result"]["best_mrr"]
            with_it.append(cell["result"]["regret"])
            without_it.append(best - scores[f"{head} · none"])
    if not pairs:
        return []
    lines = [
        f"### `{_embedder(document)[0]}`",
        "",
        "| retriever | MRR@10 without a reranker | with BM25 rerank | change | cell pairs worse |",
        "|---|---|---|---|---|",
    ]
    for retriever, rows in pairs.items():
        total = sum(w for _, _, w in rows)
        plain = sum(a * w for a, _, w in rows) / total
        reranked = sum(b * w for _, b, w in rows) / total
        worse = sum(1 for a, b, _ in rows if b < a - 1e-9)
        lines.append(
            f"| {retriever} | {plain:.3f} | {reranked:.3f} | {reranked - plain:+.3f} | "
            f"{worse}/{len(rows)} |"
        )
    if with_it:
        n = len(with_it)
        default = view["default_summary"]
        also = f" (fixed default: {default['mean_regret']:.3f})" if default else ""
        lines += [
            "",
            f"Nearest grid cell of each recommendation that reranks with BM25 ({n} of "
            f"{len(document['groups'])} groups): mean regret {sum(with_it) / n:.3f} as "
            f"recommended, {sum(without_it) / n:.3f} for the same cell without the reranker{also}.",
        ]
    return lines


def _why_section(calibrations: Sequence[Mapping[str, Any]], *, in_sample: bool = True) -> list[str]:
    """What the BM25 rerank does, from the revision 2 runs that recommended it (R4 acted on it);
    without such runs, from whatever runs there are."""
    before_r4 = [d for d in calibrations if _revision(d) == EVIDENCE_REVISION - 1]
    tables = [t for d in before_r4 or calibrations if (t := _rerank_effect(d))]
    if not tables:
        return []
    cells = "the same in-sample" if in_sample else "these same"
    discards = (
        "re-orders the retrieved candidates by words alone, which discards the ranking the "
        "embedder produced."
    )
    if before_r4:
        lines = [
            "## What explained the recommender's result before R4: its reranker",
            "",
            "With no cross-encoder available the corrected rules (revision 2) recommended a BM25 "
            f"rerank whatever the embedder. It {discards} This is a diagnostic from {cells} cells "
            "of the revision 2 runs, not a tested improvement. R4 (revision 3) acted on it: with "
            "a real embedder no reranker is recommended now; the hash embedder keeps the BM25 "
            "rerank.",
        ]
    else:
        lines = [
            "## What the BM25 rerank does in these cells",
            "",
            f"A BM25 rerank {discards} This is a diagnostic from {cells} cells, not a tested "
            "improvement.",
        ]
    for table in tables:
        lines += ["", *table]
    return lines


def _parity_section(documents: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = ["## Benchmark against the product: keyword and hybrid search", ""]
    if not documents:
        note = "Not measured for these results: the comparison needs Postgres (`bench parity`)."
        return [*lines, note]
    first = documents[0]
    chunking = first["chunking"]
    lines += [
        "The benchmark searches in memory (BM25, which weighs rare terms up); the product "
        "searches Postgres (`ts_rank_cd`, which does not). Both match any term. The same "
        f"{first['questions']} answerable questions over the same {first['chunks']} chunks "
        f"({chunking['method']} {chunking['chunk_size']}/{chunking['overlap']}, "
        f"top {first['top_k']}, alpha {first['alpha']}):",
        "",
        "| embedder | strategy | MRR@10 memory | MRR@10 Postgres | recall@10 memory "
        "| recall@10 Postgres |",
        "|---|---|---|---|---|---|",
    ]
    for d in documents:
        for strategy, backends in d["results"].items():
            memory, postgres = backends["memory"], backends["postgres"]
            lines.append(
                f"| `{_embedder(d)[0]}` | {strategy} | {memory['mrr@10']:.3f} | "
                f"{postgres['mrr@10']:.3f} | {memory['recall@10']:.3f} | "
                f"{postgres['recall@10']:.3f} |"
            )
    gaps = [
        b["memory"]["mrr@10"] - b["postgres"]["mrr@10"]
        for d in documents
        for b in d["results"].values()
    ]
    lines += [
        "",
        "Keyword search does not use the embedder. The largest MRR@10 difference (memory minus "
        f"Postgres) is {max(gaps, key=abs):+.3f}. Every other figure in this report is from the "
        "in-memory backend, so read it with that difference in mind. This compares one chunking "
        "configuration without a reranker.",
    ]
    return lines


def _chunker_of(cell: Mapping[str, Any]) -> str:
    return str(cell["label"]).split(" · ")[0]


def _chunk_size_table(
    cells: Sequence[tuple[Mapping[str, Any], float]],
) -> list[str]:
    """Mean metrics per chunker over `cells`, each with its weight (its question count)."""
    by_chunker: dict[str, list[tuple[Mapping[str, Any], float]]] = {}
    for cell, weight in cells:
        by_chunker.setdefault(_chunker_of(cell), []).append((cell, weight))
    keys = ("hit@5", MRR_KEY, BUDGET_HIT, BUDGET_MRR)
    lines = [
        "| chunker | hit@5 | MRR@10 | hit@2000c | MRR@2000c |",
        "|---|---|---|---|---|",
    ]
    for chunker, rows in by_chunker.items():
        total = sum(w for _, w in rows)
        values = [sum(c["metrics"][k] * w for c, w in rows) / total for k in keys]
        lines.append(f"| {chunker} | " + " | ".join(f"{v:.3f}" for v in values) + " |")
    return lines


def _chunk_sizes_section(
    calibrations: Sequence[Mapping[str, Any]], sweeps: Sequence[Mapping[str, Any]]
) -> list[str]:
    lines = [
        "## Chunk sizes, at fixed k and at equal characters",
        "",
        "Means over the retrievers and rerankers of the grid, stubbed reranker left out. "
        "`hit@2000c` and `MRR@2000c` count only the first "
        f"{BUDGET_CHARS:,} retrieved characters; the chunk that crosses the limit is cut there. "
        "Rankings hold at most 10 results, so a chunker with very small chunks can read less "
        "than the budget.",
    ]
    for d in sweeps:
        stubbed = {"llm_pointwise", "llm_listwise"}
        cells = [
            (c, 1.0)
            for c in d["configs"]
            if c["status"] == "ok" and c["reranker"]["name"] not in stubbed
        ]
        env = d["environment"]
        lines += [
            "",
            f"### Whole corpus, `{_embedder(d)[0]}` ({env['golden_counts']['answerable']} "
            f"questions, {env['corpus_chars']:,} characters)",
            "",
            *_chunk_size_table(cells),
        ]
        if failed := [c for c in d["configs"] if c["status"] != "ok"]:
            names = "; ".join(_short_cell(c["label"]) for c in failed)
            lines += ["", f"{len(failed)} cell(s) failed and are not in these means: {names}."]
    for d in calibrations:
        excluded = set(d["headline"]["excluded_rerankers"])
        cells = [
            (c, float(g["golden_counts"]["answerable"]))
            for g in _complete(d)
            for c in g["cells"]
            if c["status"] == "ok" and str(c["label"]).split(" · ")[-1] not in excluded
        ]
        lines += [
            "",
            f"### Per-group indexes, `{_embedder(d)[0]}` (weighted by questions)",
            "",
            *_chunk_size_table(cells),
        ]
        if note := _missing(d["headline"].get("incomplete", []), len(d["groups"])):
            lines += ["", f"{note}."]
    return lines


def _mmr_section(document: Mapping[str, Any]) -> list[str]:
    """Where an index is too small for MMR to choose anything."""
    spec = document["spec"]
    if not any(r["name"] == "mmr" for r in spec["retrievers"]):
        return []
    reranked, plain = spec["candidates"], max([10, *spec["k_values"], *spec["recall_ks"]])
    groups = document["groups"]
    by_group = [
        {_chunker_of(c): int(c["chunks"]) for c in g["cells"] if c["status"] == "ok"}
        for g in groups
    ]
    chunkers = dict.fromkeys(chunker for sizes in by_group for chunker in sizes)
    # None where every cell of that chunker failed in the group: the column must stay.
    counts = {chunker: [sizes.get(chunker) for sizes in by_group] for chunker in chunkers}
    known = [n for row in counts.values() for n in row if n is not None]
    small = sum(1 for n in known if n <= reranked)
    total = len(known)
    lines = [
        "## Where MMR could not differ from semantic search",
        "",
        f"MMR differs only if the index holds more chunks than it returns: {reranked} to a "
        f"reranker, {plain} without one. Chunks per group (`{_embedder(document)[0]}`; "
        f"\u2021: at most {reranked}, so a reranker gets every chunk from either strategy and "
        "those cells do not test MMR, apart from how ties break):",
        "",
        "| chunker | " + " | ".join(g["group"] for g in groups) + " |",
        "|---|" + "---|" * len(groups),
    ]
    for chunker, chunk_counts in counts.items():
        marked = [
            "n/a" if n is None else f"{n} \u2021" if n <= reranked else str(n) for n in chunk_counts
        ]
        lines.append(f"| {chunker} | " + " | ".join(marked) + " |")
    lines += [
        "",
        f"{small} of {total} group indexes are that small. Without a reranker the order still "
        f"matters, so MMR can score differently; where an index has at most {plain} chunks it "
        "returns the same set as semantic search.",
    ]
    if pool := document["environment"].get("candidate_pool"):
        lines += [
            "",
            f"MMR here chooses from {pool} candidates. The product's MMR chooses from the larger "
            f"of `fetch_k` ({DEFAULT_FETCH_K} by default) and twice the number of chunks asked "
            "for, so at its defaults without a reranker it chooses from fewer than these cells do.",
        ]
    return lines


def _before_and_after(documents: Sequence[Mapping[str, Any]]) -> list[str]:
    """Recommendation and exact result per group, at the first and the latest rules revision."""
    by_model: dict[str, list[Mapping[str, Any]]] = {}
    for d in documents:
        by_model.setdefault(_embedder(d)[0], []).append(d)
    rows: list[str] = []
    for model, runs in by_model.items():
        ordered = sorted((d for d in runs if _revision(d) < EVIDENCE_REVISION), key=_revision)
        if len(ordered) < 2:
            continue
        before, after = ordered[0], ordered[-1]
        old = {g["group"]: g for g in before["groups"]}
        for g in after["groups"]:
            name = g["group"]
            was = old[name]["recommendation"]["primaries"]
            now = g["recommendation"]["primaries"]
            rows.append(
                f"| `{model}` | {name} | {_recommended(was)} | "
                f"{_recommended(now) if now != was else 'unchanged'} | "
                f"{_at(before['headline']['groups'][name]['recommended_result'])} | "
                f"{_at(after['headline']['groups'][name]['recommended_result'])} |"
            )
    if not rows:
        return []
    return [
        "",
        "## The short-document modifier: before and after",
        "",
        "F-SUG-04 takes 200 characters off the chunk size when the text holds under 500 words. "
        "Corrected: a `code_aware` choice is no longer made smaller, because the chunker then "
        "splits definitions, the same harm that already protects it from a change of method. The "
        "input is still the word total of the whole corpus. The reasoning is in "
        "`docs/build-log.md` (P22b), written before these runs. The correction was prompted by the "
        'P22 result for the code group on this same corpus, so "after" is not an independent '
        "test of it.",
        "",
        "| embedder | group | recommended before | recommended after | exact before: MRR@10 (rank) "
        "| exact after: MRR@10 (rank) |",
        "|---|---|---|---|---|---|",
        *rows,
    ]


def _one_best(document: Mapping[str, Any]) -> dict[str, float] | None:
    """Mean regrets against one best per group, over the grid cells and the recommendation run
    exactly, for every choice alike. The headline lets a recommendation outside the grid count in
    its own best only."""
    view = document["headline"]
    excluded = set(view["excluded_rerankers"])
    rows: list[tuple[float, float, float]] = []
    for g in _complete(document):
        grid = [
            c["metrics"][MRR_KEY]
            for c in g["cells"]
            if c["status"] == "ok" and str(c["label"]).split(" · ")[-1] not in excluded
        ]
        h = view["groups"][g["group"]]
        exact, default = h["recommended_result"], h["default_result"]
        if exact is None or default is None:
            continue
        best = max([*grid, exact["mrr"]])
        rows.append((best - exact["mrr"], best - default["mrr"], best - sum(grid) / len(grid)))
    if not rows:
        return None
    means = [sum(column) / len(rows) for column in zip(*rows, strict=True)]
    return {"recommender": means[0], "default": means[1], "random": means[2]}


def _r4_section(documents: Sequence[Mapping[str, Any]]) -> list[str]:
    """Revision 2 against revision 3, per embedder and group."""
    runs: dict[str, dict[int, Mapping[str, Any]]] = {}
    for d in documents:
        runs.setdefault(_embedder(d)[0], {})[_revision(d)] = d
    pairs = [
        (model, by[EVIDENCE_REVISION - 1], by[EVIDENCE_REVISION])
        for model, by in runs.items()
        if {EVIDENCE_REVISION - 1, EVIDENCE_REVISION} <= set(by)
        and _exact(by[EVIDENCE_REVISION - 1])
        and _exact(by[EVIDENCE_REVISION])
    ]
    if not pairs:
        return []
    chosen = any(_chosen_on_these(after) for _, _, after in pairs)
    intro = (
        "R4 starts from the fixed default (recursive 512/50, hybrid, no reranker) and leaves it "
        "only where the benchmark supported that: code_aware 400/0 for code-heavy content, and a "
        "reranker only after the offline hash embedder. The reasoning is in `docs/build-log.md` "
        "(R4), written before the rules changed."
    )
    if chosen:
        intro += (
            ' **The rules were chosen on these same numbers**, so "after" is not a test of them '
            "and says nothing about another corpus."
        )
    lines = [
        "",
        "## R4 rules: before and after",
        "",
        intro,
        "",
        "Mean regret in MRR@10, recommendation run exactly as recommended (lower is better):",
        "",
        "| embedder | rules | recommender | random cell | fixed default |",
        "|---|---|---|---|---|",
    ]
    for model, before, after in pairs:
        for d in (before, after):
            view, main = d["headline"], _exact(d)
            assert main is not None
            default = view["default_summary"]
            lines.append(
                f"| `{model}` | {RULE_LABELS[_revision(d)]} | {main['mean_regret']:.3f} | "
                f"{view['summary']['mean_regret_of_grid']:.3f} | "
                f"{_num(default['mean_regret'] if default else None)} |"
            )
    lines.append("")
    for model, before, after in pairs:
        old, new = _exact(before), _exact(after)
        assert old is not None and new is not None
        direction = _direction(old["mean_regret"], new["mean_regret"])
        line = (
            f"- `{model}`: the result is {direction}, {old['mean_regret']:.3f} to "
            f"{new['mean_regret']:.3f}. The recommendation is now the fixed default itself in "
            f"{_defaults_picked(after)}"
        )
        others = _not_default(after)
        line += f" (not in: {', '.join(others)})." if others else "."
        if all(
            g["recommendation"]["primaries"]["reranking"]["method"] != "none"
            for g in _complete(after)
        ):
            line += " It keeps a reranker in every group, which the fixed default does not have."
        if one := _one_best(after):
            line += (
                " Against one best per group for every choice: recommender "
                f"{one['recommender']:.3f}, fixed default {one['default']:.3f}, random cell "
                f"{one['random']:.3f}."
            )
        lines.append(line)
    lines += [
        "",
        "The headline counts a recommended cell that is outside the grid in the best for the "
        "recommender only, so it can show the fixed default closer than it is; the figures "
        "against one best per group do not.",
        "",
        "| embedder | group | recommended before | recommended after | before: MRR@10 (rank) "
        "| after: MRR@10 (rank) |",
        "|---|---|---|---|---|---|",
    ]
    for model, before, after in pairs:
        earlier = {g["group"]: g for g in before["groups"]}
        for g in after["groups"]:
            name = g["group"]
            was = earlier[name]["recommendation"]["primaries"]
            now = g["recommendation"]["primaries"]
            lines.append(
                f"| `{model}` | {name} | {_recommended(was)} | "
                f"{_recommended(now) if now != was else 'unchanged'} | "
                f"{_at(before['headline']['groups'][name]['recommended_result'])} | "
                f"{_at(after['headline']['groups'][name]['recommended_result'])} |"
            )
    return lines


def _in_sample(document: Mapping[str, Any]) -> bool:
    """Whether it was measured on the sample corpus and golden set (older documents all were)."""
    return bool(document["environment"].get("in_sample", True))


def _sources(documents: Sequence[Mapping[str, Any]]) -> str:
    pairs = dict.fromkeys(
        (str(d["environment"].get("corpus")), str(d["environment"].get("golden")))
        for d in documents
    )
    return "; ".join(f"Corpus: {corpus}, questions: {golden}" for corpus, golden in pairs)


def _caveats(
    calibrations: Sequence[Mapping[str, Any]],
    abs_: Sequence[Mapping[str, Any]],
    others: Sequence[Mapping[str, Any]] = (),
    heldout: str | None = None,
) -> list[str]:
    lines = ["## Read this first", ""]
    providers = {_embedder(d) for d in [*calibrations, *abs_]}
    for model, provider in sorted(providers, key=lambda m: m[1] == "retrivex"):
        if provider == "retrivex":
            lines.append(
                f"- **Hash embedder** (`{model}`): token hashing, not a semantic model. It favours "
                "lexical overlap, so its numbers say little about real embedding models."
            )
        else:
            lines.append(
                f"- **Real embedder** (`{model}`): a small local model, run on a CPU, with the "
                "query instruction of its model card. One model; others may rank cells differently."
            )
    in_sample = all(_in_sample(d) for d in [*calibrations, *abs_, *others])
    # What the rules pick after the hash, and who wrote the questions, are known of the sample only.
    after_hash = (
        " After the hash embedder it recommends `flashrank` (BM25) here, and a cross-encoder where "
        "the `local` extra is installed, which these runs do not measure."
    )
    lines += [
        "- **Fake LLM**: an offline stub stands in wherever a language model would run. No real "
        "LLM was called, so cells reranked by `llm_pointwise` are left out of the headline.",
        "- **No cross-encoder** was run in these calibrations, and the recommender was told none "
        "is available. After a real embedder it now recommends no reranker either way."
        + (after_hash if in_sample else ""),
        "- **Labels are agent-curated**, not human: the corpus and the golden questions were "
        "written by coding agents for this project, with verbatim evidence quotes."
        if in_sample
        else "- **Labels**: how this corpus and its questions were written is not recorded here.",
    ]
    if calibrations:
        groups = calibrations[0]["groups"]
        sizes = ", ".join(
            f"{g['group']} {g['golden_counts']['answerable']} questions / "
            f"{len(g['documents'])} documents / {g['chars']:,} characters"
            for g in groups
        )
        lines.append(
            f"- **Small corpus and groups**: {sizes}. One question moves a group's MRR by several "
            "hundredths, and many cells tie. Rank is 1 + the number of cells with a strictly "
            "higher MRR@10, so tied cells share the better rank."
        )
    elif abs_:
        env = abs_[0]["environment"]
        lines.append(
            f"- **Small corpus**: {len(env['documents'])} documents, {env['corpus_chars']:,} "
            "characters."
        )
    documents = [*calibrations, *abs_, *others]
    if in_sample:
        lines.append(
            "- **In-sample**: the rules and these results share one corpus, and the `measured` "
            "block the recommend API attaches comes from it. This is not independent validation."
        )
        if any(_chosen_on_these(d) for d in calibrations):
            lines.append(
                "- **The evidence-based rules were chosen on these numbers**: how they score here "
                "was known before they were written."
            )
        if documents:
            lines.append(f"- {_sources(documents)}.")
    else:
        lines.append(f"- {_sources(documents)}. Not the sample corpus.")
    if heldout:
        lines.append(
            "- **Held-out test**: the rules were also run once on documents nobody tuned on: "
            f"[{heldout}]({heldout})."
        )
    return lines


def render_benchmark_report(
    calibrations: Sequence[Mapping[str, Any]],
    abs_: Sequence[Mapping[str, Any]],
    parity: Sequence[Mapping[str, Any]] = (),
    sweeps: Sequence[Mapping[str, Any]] = (),
    *,
    heldout: str | None = None,
) -> str:
    """`docs/benchmark-report.md`, built only from result documents (calibrations carry their
    `headline`, see `calibrate.headline_view`). A real embedder leads. `heldout` names the
    held-out report beside it, when there is one."""
    runs, ab_runs = _current(calibrations), _current(abs_)
    others = [*parity, *sweeps]
    in_sample = all(_in_sample(d) for d in [*runs, *ab_runs, *others])
    lines = [
        "# Retrivex benchmark report",
        "",
        "Generated from `bench/results/{default,calibration*,contextual_ab*,parity*}/results.json` "
        "by `retrivex bench calibrate`, `retrivex bench ab` and `retrivex bench parity`. Do not "
        "edit by hand.",
        "",
    ]
    newest: dict[str, Mapping[str, Any]] = {}
    for d in sorted(runs, key=_revision):
        newest[_embedder(d)[0]] = d
    current = [d for d in runs if newest[_embedder(d)[0]] is d]
    previous = {
        _embedder(d)[0]: d for d in runs if _revision(d) == _revision(newest[_embedder(d)[0]]) - 1
    }
    if runs:
        main = runs[0]
        lines += [
            "## Result",
            "",
            _verdict(main, previous.get(_embedder(main)[0])),
            "",
            *[
                line
                for d in runs[1:]
                if _revision(d) == _revision(main) and _embedder(d) != _embedder(main)
                for line in (_also(d, previous.get(_embedder(d)[0])), "")
            ],
            "Every calibration run over the headline grid (the grid without the stubbed LLM "
            f"reranker: {_cells_ran(main['headline'])}), by MRR@10:",
            "",
            *_summary_of_runs(runs),
            "",
            f"The same by MRR within {BUDGET_CHARS:,} retrieved characters, which does not "
            "reward larger chunks:",
            "",
            *_summary_of_runs(runs, budget=True),
            "",
            *_why_section(runs, in_sample=in_sample),
            "",
            # The history of the published numbers says nothing about another corpus.
            *([*_what_changed(runs, ab_runs, sweeps), ""] if in_sample else []),
            *_parity_section(parity),
            "",
        ]
    lines += [*_caveats(runs, ab_runs, others, heldout), ""]
    if runs:
        # One run per embedder: the grid cells of its earlier rules are the same.
        lines += [*_chunk_sizes_section(current, sweeps), ""]
        lines += [*_mmr_section(runs[0]), ""]
    lines += ["## Recommender calibration", ""]
    if not runs:
        lines.append("No calibration results file was found: run `retrivex bench calibrate`.")
    else:
        lines += [
            "For each group: analyse its documents as a project would be, take the rule engine's "
            f"recommendation (priority {runs[0]['priority']}, budget {runs[0]['budget']}), run the "
            "whole sweep grid on those documents and that group's questions, and see where the "
            "recommendation lands, both as the nearest grid cell and run exactly as recommended.",
        ]
        for d in current:
            env = d["environment"]
            lines += [
                "",
                f"### By group: `{_embedder(d)[0]}`, {RULE_LABELS[_revision(d)]} rules",
                "",
                f"Commit {env['git_sha']}, {env['generated_at']}.",
                "",
                *_group_rows(d),
                "",
                *_budget_group_rows(d),
            ]
        lines += _before_and_after(runs)
        lines += _r4_section(runs)
        lines += [
            "",
            "## Secondary: the full grid, stubbed reranker included",
            "",
            "The `llm_pointwise` cells score with a stub, not a model. They are shown so the "
            "headline's exclusion can be checked.",
        ]
        for d in current:
            lines += [
                "",
                f"### Full grid: `{_embedder(d)[0]}`, {RULE_LABELS[_revision(d)]} rules",
                "",
                *calibration_tables(d),
            ]
    lines += ["", "## Contextual chunking A/B", ""]
    if not ab_runs:
        lines.append("No A/B results file was found: run `retrivex bench ab`.")
    else:
        lines.append(
            "Recursive 512/50 against the same chunks with a context prefix, over the whole corpus."
        )
        for d in ab_runs:
            env = d["environment"]
            lines += [
                "",
                f"### A/B with `{_embedder(d)[0]}`",
                "",
                f"Commit {env['git_sha']}, {env['generated_at']}.",
                "",
                *[line.replace("### ", "#### ") for line in ab_tables(d)],
            ]
    lines.append("")
    return "\n".join(lines)
