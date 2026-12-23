"""Recommender calibration and the contextual-retrieval A/B (BUILD_PLAN P22), never a hosted model.

The embedder is the offline hash by default, or a local model on request; the LLM is always the
fake stub. The **headline** of a calibration leaves out every grid cell that reranks with that stub
(`headline_view`), because such a cell is not a real result; the full grid is reported beside it.
No cross-encoder is used: it is marked unavailable to the recommender, so the recommendation does
not depend on whether the `local` extra is installed.

**Calibration.** Per golden group: analyse that group's documents as the product would analyse a
project holding them, take the rule engine's recommendation, map it to the nearest cell of the
sweep grid, run the whole grid over the group's documents and items, and report where the
recommended cell ranks by MRR@10. A second pass searches the same items against the whole corpus
(a sensitivity check; the headline numbers are the first pass).

The grid usually has no cell with exactly the recommended sizes, so each recommendation is also run
exactly as recommended and ranked among the grid cells plus itself. That second result is what the
recommend API reports as `measured`: it is the only one measured for that configuration.

Failures: a cell with a failed query is a failed cell. Every mean (recommender, nearest cell,
fixed default, random) is taken over the same groups: those in which every grid cell ran and the
nearest, default and exact results exist. The others are listed under `incomplete`, and every
failed cell under `failed_cells`.

Ties: `rank` is 1 + the number of cells with a strictly higher MRR@10, so cells with equal MRR
share a rank. `top1` / `top3` mean `rank <= 1` / `rank <= 3`; the number of tied cells and the
share of the grid that would pass by chance are reported with them.

**A/B.** The contextual sweep over the whole corpus, compared arm by arm (retriever x reranker)
on failure rate@20 = 1 - recall@20.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import anyio.to_thread

from retrivex.analysis import report as analysis_report
from retrivex.bench import report
from retrivex.bench.config import (
    DEFAULT_EMBEDDING_MODEL,
    NO_RERANKER,
    RerankerSpec,
    RetrieverSpec,
    SweepConfig,
    SweepError,
    SweepSpec,
    chunker_label,
)
from retrivex.bench.golden import CorpusDoc, GoldenItem, check_groups
from retrivex.bench.sweep import (
    BUDGET_HIT,
    BUDGET_MRR,
    EmbeddingCache,
    Progress,
    prepare_items,
    run_sweep,
)
from retrivex.chunking.base import ChunkConfig
from retrivex.chunking.bridges import build_context
from retrivex.chunking.registry import chunk_text
from retrivex.config import Settings
from retrivex.providers.llm.fake import FakeLLM
from retrivex.recommend import confidence, vocabulary
from retrivex.recommend.modifiers import RULES_REVISION

PRIORITY = analysis_report.DEFAULT_PRIORITY
BUDGET = analysis_report.DEFAULT_BUDGET
TOLERANCE = 1e-9
# Chunking methods absent from the grid, and the grid family measured instead.
CHUNKER_FAMILIES = {"code_aware": "recursive", "paragraph": "recursive"}
CHUNKER_FAMILIES |= {"sentence_window": "sentence"}
FALLBACK_FAMILY = "recursive"
FALLBACK_RETRIEVER = "hybrid"  # every fallback chain of the engine ends here
RERANKER_NAMES = {"flashrank": "bm25", "bm25": "bm25", "none": NO_RERANKER}  # D24
# Any other reranker scores query-passage pairs with a model; the grid's one is llm_pointwise.
FALLBACK_RERANKER = "llm_pointwise"
AB_RECALL = "recall@20"
# Rerankers that only call the language model, which these runs replace with a stub.
LLM_RERANKERS = frozenset({"llm_pointwise", "llm_listwise"})


def offline_settings(embedding_model: str = DEFAULT_EMBEDDING_MODEL) -> Settings:
    """Settings with no provider keys, the fake LLM and `embedding_model` (the hash embedder unless
    a local model is asked for), whatever the environment or a `.env` file says: these runs must
    never call a hosted model."""
    return Settings().model_copy(
        update={
            "llm_provider": "fake",
            "llm_base_url": None,
            "llm_api_key": None,
            "llm_model": Settings.model_fields["llm_model"].default,
            "openai_api_key": None,
            "cohere_api_key": None,
            "default_embedding_model": embedding_model,
            "enable_nli": False,
            "bench_results_dir": None,
        }
    )


# -- the recommendation and its grid cell --------------------------------------------------------


def benchmark_vocabulary(settings: Settings) -> vocabulary.Vocabulary:
    """What the recommender may choose in a benchmark run: everything available, except the
    rerankers that would need a local cross-encoder (none is downloaded)."""
    vocab = vocabulary.build(settings)
    return vocabulary.Vocabulary(
        [
            replace(
                t,
                status="unavailable",
                reason="no cross-encoder is used in benchmark runs",
                executes_as=None,
            )
            if t.stage == "reranking" and t.extra.get("needs") == "local"
            else t
            for t in vocab.techniques
        ],
        settings,
    )


def group_recommendation(docs: Sequence[CorpusDoc], settings: Settings) -> dict[str, Any]:
    """What the product's project analysis says about these documents."""
    sources = [analysis_report.Source(d.name, d.text) for d in docs]
    analysis = analysis_report.analyze_corpus(
        sources,
        vocabulary=benchmark_vocabulary(settings),
        priority=PRIORITY,
        budget=BUDGET,
    )
    recommendation = analysis.get("pipeline_recommendation") or {}
    if recommendation.get("status") != "ok":
        raise SweepError(f"no recommendation for documents {[d.name for d in docs]}")
    stages = recommendation["stages"]
    primaries = confidence.primary_config(
        stages["chunking"]["primary"]["params"],
        stages["retrieval"]["primary"]["params"],
        stages["reranking"]["primary"]["params"],
        stages["embedding"]["primary"]["id"],
    )
    return {
        "doc_type": analysis["document_type"],
        "corpus_size": analysis["corpus_size"],
        "signals_fingerprint": confidence.signals_fingerprint(
            analysis["content_signals"], analysis["document_type"]
        ),
        "primaries": primaries,
        "augmentations": {
            name: [a["id"] for a in stage["augmentations"]]
            for name, stage in stages.items()
            if stage["augmentations"]
        },
        "confidence": recommendation["confidence"]["overall"],
    }


@dataclass(frozen=True)
class GridMatch:
    cell: SweepConfig
    mismatches: list[dict[str, str]]

    @property
    def exact(self) -> bool:
        return not self.mismatches


def _describe_chunking(params: Mapping[str, Any]) -> str:
    method = str(params["method"])
    if method == "contextual":
        method = f"contextual({params.get('base_method', 'recursive')})"
    return f"{method} {params['chunk_size']}/{params['overlap']}"


def _nearest_chunker(params: Mapping[str, Any], grid: Sequence[ChunkConfig]) -> ChunkConfig:
    method = str(params["method"])
    if method == "contextual":
        method = str(params.get("base_method", FALLBACK_FAMILY))
    family = [c for c in grid if c.method == method]
    if not family:
        fallback = CHUNKER_FAMILIES.get(method, FALLBACK_FAMILY)
        family = [c for c in grid if c.method == fallback] or list(grid)
    size, overlap = int(params["chunk_size"]), int(params["overlap"])
    return min(
        family,
        key=lambda c: (abs(c.chunk_size - size), abs(c.overlap - overlap), c.chunk_size),
    )


def map_to_grid(primaries: Mapping[str, Any], spec: SweepSpec) -> GridMatch:
    """The grid cell nearest to the recommendation: chunker family then size, retriever,
    reranker. Every difference is listed in `mismatches`."""
    chunking = primaries["chunking"]
    chunker = _nearest_chunker(chunking, spec.chunkers)
    mismatches: list[dict[str, str]] = []

    def differs(stage: str, recommended: str, measured: str) -> None:
        mismatches.append({"stage": stage, "recommended": recommended, "measured": measured})

    if (chunker.method, chunker.chunk_size, chunker.overlap) != (
        chunking["method"],
        chunking["chunk_size"],
        chunking["overlap"],
    ):
        differs(
            "chunking",
            _describe_chunking(chunking),
            f"{chunker.method} {chunker.chunk_size}/{chunker.overlap}",
        )

    wanted = str(primaries["retrieval"]["strategy"])
    by_name: dict[str, RetrieverSpec] = {r.name: r for r in spec.retrievers}
    retriever = by_name.get(wanted) or by_name.get(FALLBACK_RETRIEVER) or spec.retrievers[0]
    if retriever.name != wanted:
        differs("retrieval", wanted, retriever.name)

    method = str(primaries["reranking"]["method"])
    rerankers: dict[str, RerankerSpec] = {r.name: r for r in spec.rerankers}
    name = method if method in rerankers else RERANKER_NAMES.get(method, FALLBACK_RERANKER)
    reranker = rerankers.get(name) or spec.rerankers[0]
    # flashrank and bm25 are one implementation (D24), so that mapping is not a mismatch.
    if reranker.name != RERANKER_NAMES.get(method, method):
        differs("reranking", method, reranker.name)

    embedding = str(primaries["embedding"])
    model = embedding if embedding in spec.embedding_models else spec.embedding_models[0]
    if model != embedding:
        differs("embedding", embedding, model)
    return GridMatch(SweepConfig(chunker, model, retriever, reranker), mismatches)


def recommended_spec(primaries: Mapping[str, Any], spec: SweepSpec) -> SweepSpec:
    """A one-cell sweep of exactly the recommended configuration (retriever parameters are the
    grid's for that strategy, so only the recommendation differs from the grid)."""
    retrieval = str(primaries["retrieval"]["strategy"])
    params = next((dict(r.params) for r in spec.retrievers if r.name == retrieval), {})
    reranking = primaries["reranking"]
    return spec.model_copy(
        update={
            "chunkers": [ChunkConfig.model_validate(primaries["chunking"])],
            "embedding_models": [str(primaries["embedding"])],
            "retrievers": [RetrieverSpec(name=retrieval, params=params)],
            "rerankers": [
                RerankerSpec(
                    name=str(reranking["method"]),
                    parameters=dict(reranking.get("parameters", {})),
                )
            ],
        }
    )


# -- ranking -------------------------------------------------------------------------------------


def rank_cell(
    configs: list[dict[str, Any]], config_id: str, metric: str = report.MRR_KEY
) -> dict[str, Any]:
    """Where one cell stands by `metric` (MRR@10), with ties and the chance baselines made
    explicit. The `mrr` and `best_mrr` of the result are values of that metric."""
    order = report.ranked(configs, metric)
    if not order:
        raise SweepError("no cell of the sweep succeeded")
    scores = {c["id"]: c["metrics"][metric] for c in order}
    if config_id not in scores:
        raise SweepError(f"the recommended cell {config_id} did not run")
    values = list(scores.values())

    def rank_of(score: float) -> int:
        return 1 + sum(1 for v in values if v > score + TOLERANCE)

    mine, best = scores[config_id], values[0]
    rank = rank_of(mine)
    tied = sum(1 for v in values if abs(v - mine) <= TOLERANCE) - 1
    best_cells = [c for c in order if c["metrics"][metric] >= best - TOLERANCE]
    return {
        "mrr": mine,
        "best_mrr": best,
        "regret": best - mine,
        "rank": rank,
        "rank_worst_of_ties": rank + tied,
        "tied_with_recommended": tied,
        "cells": len(values),
        "top1": rank <= 1,
        "top3": rank <= 3,
        "best_count": len(best_cells),
        "best_labels": [c["label"] for c in best_cells[:3]],
        "chance_top1": len(best_cells) / len(values),
        "chance_top3": sum(1 for v in values if rank_of(v) <= 3) / len(values),
        "mean_regret_of_grid": sum(best - v for v in values) / len(values),
    }


def _rank_if_ran(
    configs: list[dict[str, Any]], config_id: str, metric: str = report.MRR_KEY
) -> dict[str, Any] | None:
    """`rank_cell`, or None when that cell did not run."""
    if not any(c["id"] == config_id and c["status"] == "ok" for c in configs):
        return None
    return rank_cell(configs, config_id, metric)


def _gap(
    cells: Sequence[Mapping[str, Any]],
    nearest_id: str,
    default_id: str | None,
    exact: Mapping[str, Any],
    *,
    stubbed_exact: bool = False,
) -> str | None:
    """Why a group cannot enter the means, or None when it is complete: every grid cell ran, and
    so did the nearest, the default (when the grid has it) and the exact recommendation."""
    status = {c["id"]: c["status"] for c in cells}
    reasons: list[str] = []
    if exact["status"] != "ok":
        reasons.append(f"exact cell failed: {exact['error']}")
    elif stubbed_exact:
        reasons.append("exact recommendation scored by the stub LLM")
    for name, config_id in (("nearest", nearest_id), ("default", default_id)):
        if config_id is not None and status.get(config_id) != "ok":
            reasons.append(f"{name} cell failed")
    failed = sum(1 for s in status.values() if s != "ok")
    if failed:
        reasons.append(f"{failed} of {len(status)} grid cells failed")
    return "; ".join(reasons) or None


def aggregate(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """`results` are `rank_cell` records, one per group."""
    n = len(results)
    if n == 0:
        raise SweepError("no group to aggregate")
    return {
        "groups": n,
        "top1": sum(1 for r in results if r["top1"]),
        "top1_unique": sum(1 for r in results if r["top1"] and r["tied_with_recommended"] == 0),
        "top3": sum(1 for r in results if r["top3"]),
        "mean_regret": sum(r["regret"] for r in results) / n,
        "max_regret": max(r["regret"] for r in results),
        "expected_top1_by_chance": sum(r["chance_top1"] for r in results),
        "expected_top3_by_chance": sum(r["chance_top3"] for r in results),
        "mean_regret_of_grid": sum(r["mean_regret_of_grid"] for r in results) / n,
    }


def _default_cell(spec: SweepSpec, settings: Settings) -> str | None:
    """The id of the fixed product default (512/50, hybrid, no reranker), for comparison."""
    primaries = confidence.primary_config(
        {"method": "recursive", "chunk_size": 512, "overlap": 50},
        {"strategy": "hybrid"},
        {"method": "none"},
        settings.default_embedding_model,
    )
    match = map_to_grid(primaries, spec)
    return match.cell.config_id if match.exact else None


# -- the headline: the grid without the stubbed cells ---------------------------------------------


def uses_fake_llm(method: str, parameters: Mapping[str, Any]) -> bool:
    """Whether a reranker's scores would come from the stub language model."""
    if method == "cascade":
        stages = parameters.get("stages")  # without stages the default cascade ends on the LLM
        return stages is None or any(s["method"] in LLM_RERANKERS for s in stages)
    return method in LLM_RERANKERS


def headline_view(document: Mapping[str, Any]) -> dict[str, Any]:
    """Ranks, regrets and summaries of a calibration document over the grid without its
    stubbed-LLM cells, computed from the stored cells: by MRR@10, and under `budget` by MRR
    within the equal character budget."""
    view = _headline(document, report.MRR_KEY)
    view["budget"] = _headline(document, BUDGET_MRR)
    return view


def _headline(document: Mapping[str, Any], metric: str) -> dict[str, Any]:
    spec = SweepSpec.model_validate(document["spec"])
    stubbed = [r.name for r in spec.rerankers if uses_fake_llm(r.name, r.parameters)]
    kept = spec.model_copy(
        update={"rerankers": [r for r in spec.rerankers if r.name not in stubbed]}
    )
    kept_ids = {c.config_id for c in kept.configs()}
    default_id = _default_cell(kept, offline_settings(kept.embedding_models[0]))

    groups: dict[str, dict[str, Any]] = {}
    incomplete: list[dict[str, str]] = []
    for group in document["groups"]:
        cells = [c for c in group["cells"] if c["id"] in kept_ids]
        primaries = group["recommendation"]["primaries"]
        match = map_to_grid(primaries, kept)
        exact = group["recommended_cell"]
        reranking = primaries["reranking"]
        stubbed_exact = uses_fake_llm(str(reranking["method"]), reranking.get("parameters", {}))
        extra = [] if exact["id"] in kept_ids else [exact]
        groups[group["group"]] = {
            "mapped": {"config_id": match.cell.config_id, "label": match.cell.label},
            "ran": sum(1 for c in cells if c["status"] == "ok"),
            "result": _rank_if_ran(cells, match.cell.config_id, metric),
            "recommended_result": _rank_if_ran(cells + extra, exact["id"], metric)
            if exact["status"] == "ok" and not stubbed_exact
            else None,
            "default_result": _rank_if_ran(cells, default_id, metric) if default_id else None,
        }
        reason = _gap(cells, match.cell.config_id, default_id, exact, stubbed_exact=stubbed_exact)
        if reason:
            incomplete.append({"group": group["group"], "reason": reason})

    left_out = {g["group"] for g in incomplete}

    def summary(key: str) -> dict[str, Any] | None:
        results = [g[key] for n, g in groups.items() if n not in left_out and g[key] is not None]
        return aggregate(results) if results else None

    return {
        "excluded_rerankers": stubbed,
        "cells": len(kept_ids),
        "summary": summary("result"),
        "recommended_summary": summary("recommended_result"),
        "default_summary": summary("default_result"),
        "incomplete": incomplete,
        "groups": groups,
    }


def _slim(cell: Mapping[str, Any]) -> dict[str, Any]:
    metrics = cell["metrics"]
    return {
        "id": cell["id"],
        "label": cell["label"],
        "status": cell["status"],
        "error": cell["error"],
        "metrics": {
            k: metrics[k]
            for k in (report.MRR_KEY, "ndcg@10", "hit@5", BUDGET_HIT, BUDGET_MRR)
            if k in metrics
        },
        "chunks": cell["chunks"].get("count"),
        "quality": dict(cell["quality"]),
    }


async def run_calibration(
    spec: SweepSpec,
    docs: Sequence[CorpusDoc],
    items: Sequence[GoldenItem],
    *,
    corpus: str,
    golden: str,
    settings: Settings | None = None,
    cache: EmbeddingCache | None = None,
    progress: Progress | None = None,
    recommendations: Mapping[str, Mapping[str, Any]] | None = None,
    rules_revision: int | None = None,
) -> dict[str, Any]:
    """The calibration `results.json` document.

    `recommendations` (per group, as `group_recommendation` returns them) are measured as given
    instead of asking the rules, and `rules_revision` says which rules made them."""
    if (recommendations is None) != (rules_revision is None):
        raise SweepError("supplied recommendations need their rules revision, and the reverse")
    if recommendations is not None and set(recommendations) != {d.group for d in docs}:
        raise SweepError("the supplied recommendations are for other groups than the corpus has")
    # A golden set that does not fit the corpus fails here, not after some groups have run.
    check_groups(docs, items, spec.groups)
    prepare_items(spec.model_copy(update={"documents": None}), docs, items)
    cfg = settings or offline_settings(spec.embedding_models[0])
    embedding_cache = cache or EmbeddingCache()
    names = sorted({d.group for d in docs})
    if spec.groups is not None:
        names = [g for g in names if g in spec.groups]
    default_id = _default_cell(spec, cfg)

    groups: list[dict[str, Any]] = []
    nearest_results: list[dict[str, Any]] = []
    default_results: list[dict[str, Any]] = []
    whole_results: list[dict[str, Any]] = []
    exact_results: list[dict[str, Any]] = []
    incomplete: list[dict[str, str]] = []
    failed_cells: list[dict[str, Any]] = []
    environment: dict[str, Any] = {}
    for group in names:
        members = [d for d in docs if d.group == group]
        recommendation = (
            group_recommendation(members, cfg)
            if recommendations is None
            else recommendations[group]
        )
        match = map_to_grid(recommendation["primaries"], spec)

        async def sweep(grid: SweepSpec, documents: list[str] | None, group: str) -> dict[str, Any]:
            restricted = grid.model_copy(update={"groups": [group], "documents": documents})
            run = await run_sweep(
                restricted,
                docs,
                items,
                settings=cfg,
                llm=FakeLLM(),
                cache=embedding_cache,
                progress=progress,
            )
            return report.build_document(run, corpus=corpus, golden=golden)

        own = await sweep(spec, [d.name for d in members], group)
        whole = await sweep(spec, None, group)
        single = recommended_spec(recommendation["primaries"], spec)
        exact = (await sweep(single, [d.name for d in members], group))["configs"][0]
        in_grid = any(c["id"] == exact["id"] for c in own["configs"])
        exact_result = (
            _rank_if_ran(own["configs"] + ([] if in_grid else [exact]), exact["id"])
            if exact["status"] == "ok"
            else None
        )
        environment = environment or whole["environment"]
        result = _rank_if_ran(own["configs"], match.cell.config_id)
        scopes = (("grid", own["configs"]), ("whole_corpus", whole["configs"]), ("exact", [exact]))
        failed_cells += [
            {"group": group, "scope": scope, "label": c["label"], "error": c["error"]}
            for scope, cells in scopes
            for c in cells
            if c["status"] != "ok"
        ]
        entry: dict[str, Any] = {
            "group": group,
            "documents": [d.name for d in members],
            "chars": own["environment"]["corpus_chars"],
            "golden_counts": own["environment"]["golden_counts"],
            "doc_type": recommendation["doc_type"],
            "corpus_size": recommendation["corpus_size"],
            "signals_fingerprint": recommendation["signals_fingerprint"],
            "recommendation": {
                "primaries": recommendation["primaries"],
                "augmentations_not_measured": recommendation["augmentations"],
                "confidence": recommendation["confidence"],
            },
            "mapped": {
                "config_id": match.cell.config_id,
                "label": match.cell.label,
                "exact": match.exact,
                "mismatches": match.mismatches,
            },
            "result": result,
            "recommended_cell": {**_slim(exact), "in_grid": in_grid},
            "recommended_result": exact_result,
            "whole_corpus_result": _rank_if_ran(whole["configs"], match.cell.config_id),
            "cells": [_slim(c) for c in own["configs"]],
        }
        if default_id is not None:
            entry["default_result"] = _rank_if_ran(own["configs"], default_id)
        groups.append(entry)

        reason = _gap(own["configs"], match.cell.config_id, default_id, exact)
        if reason:
            incomplete.append({"group": group, "reason": reason})
            continue
        for results, value in (
            (default_results, entry.get("default_result")),
            (exact_results, exact_result),
        ):
            if value is not None:
                results.append(value)
        nearest_results.append(entry["result"])
        # The whole-corpus row has its own grid, which must be complete as well.
        if all(c["status"] == "ok" for c in whole["configs"]):
            whole_results.append(entry["whole_corpus_result"])

    document = {
        "schema_version": 1,
        "kind": "calibration",
        "metric": report.MRR_KEY,
        "rules_revision": RULES_REVISION if rules_revision is None else rules_revision,
        "environment": {
            k: environment[k]
            for k in (
                "generated_at",
                "git_sha",
                "retrivex_version",
                "python",
                "embedding_providers",
                "llm_provider",
                "llm_model",
                "candidate_pool",
                "corpus",
                "golden",
                "label_source",
            )
        },
        "priority": PRIORITY,
        "budget": BUDGET,
        "spec": spec.model_dump(mode="json"),
        "summary": aggregate(nearest_results) if nearest_results else None,
        "default_summary": aggregate(default_results) if default_results else None,
        "whole_corpus_summary": aggregate(whole_results) if whole_results else None,
        "recommended_summary": aggregate(exact_results) if exact_results else None,
        "incomplete": incomplete,
        "failed_cells": failed_cells,
        "groups": groups,
    }
    document["headline"] = headline_view(document)
    return document


def render_calibration(document: Mapping[str, Any]) -> str:
    """`results.md` of a calibration run."""
    env = document["environment"]
    lines = [
        "# Recommender calibration",
        "",
        f"- Commit {env['git_sha']}, generated {env['generated_at']}.",
        f"- Embeddings {env['embedding_providers']}, LLM {env['llm_provider']}; labels "
        f"{env['label_source']}.",
        f"- Corpus: {env['corpus']}, questions: {env['golden']}.",
        "",
        "## Headline (without the stubbed LLM reranker)",
        "",
        *report.headline_tables(document),
        "",
        "## Full grid",
        "",
        *report.calibration_tables(document),
        "",
    ]
    return "\n".join(lines)


# -- contextual A/B ------------------------------------------------------------------------------


async def context_sources(spec: SweepSpec, docs: Sequence[CorpusDoc]) -> dict[str, int]:
    """How the contextual chunks of this corpus got their context (offline: `deterministic`)."""
    counts: Counter[str] = Counter()
    llm = FakeLLM()
    for chunker in spec.chunkers:
        if chunker.method != "contextual":
            continue
        for doc in docs:
            context = build_context(llm=llm, llm_model=llm.default_model, title=doc.title)
            context.metadata = dict(doc.metadata)
            # The contextual chunker calls its (fake) model back through the event loop.
            chunks = await anyio.to_thread.run_sync(chunk_text, doc.text, chunker, context)
            for chunk in chunks:
                counts[str(chunk.metadata.get("context_source", "none"))] += 1
    return dict(sorted(counts.items()))


def _reduction(baseline: float, variant: float) -> float | None:
    """Relative reduction of the failure rate; None when the baseline never fails."""
    return None if baseline <= TOLERANCE else (baseline - variant) / baseline


def compare_contextual(configs: list[dict[str, Any]]) -> dict[str, Any]:
    """Pair each contextual cell with the plain cell of the same retriever and reranker."""
    failed = [c["label"] for c in configs if c["status"] != "ok"]
    if failed:
        raise SweepError(f"A/B cells failed: {failed}")

    def arm(cell: Mapping[str, Any]) -> tuple[str, str]:
        return (
            RetrieverSpec.model_validate(cell["retriever"]).label,
            RerankerSpec.model_validate(cell["reranker"]).label,
        )

    plain = {arm(c): c for c in configs if c["chunker"]["method"] != "contextual"}
    arms: list[dict[str, Any]] = []
    for cell in configs:
        if cell["chunker"]["method"] != "contextual":
            continue
        base = plain[arm(cell)]
        items = base["quality"]["answerable_items"]
        sides: dict[str, dict[str, Any]] = {}
        for name, side in (("baseline", base), ("contextual", cell)):
            metrics = side["metrics"]
            failure = 1.0 - metrics[AB_RECALL]
            sides[name] = {
                "failure_rate@20": failure,
                "missed_items@20": failure * items,
                "recall@5": metrics["recall@5"],
                "mrr@10": metrics[report.MRR_KEY],
                "chunks": side["chunks"]["count"],
                "chunker": chunker_label(ChunkConfig.model_validate(side["chunker"])),
            }
        retriever, reranker = arm(cell)
        arms.append(
            {
                "retriever": retriever,
                "reranker": reranker,
                "items": items,
                **sides,
                "relative_reduction": _reduction(
                    sides["baseline"]["failure_rate@20"], sides["contextual"]["failure_rate@20"]
                ),
                "groups": {
                    group: {
                        "items": int(values["items"]),
                        "baseline_failure@20": 1.0 - values[AB_RECALL],
                        "contextual_failure@20": 1.0 - cell["per_group"][group][AB_RECALL],
                    }
                    for group, values in base["per_group"].items()
                },
            }
        )
    return {"metric": "failure rate@20 = 1 - recall@20", "arms": arms}


async def run_ab(
    spec: SweepSpec,
    docs: Sequence[CorpusDoc],
    items: Sequence[GoldenItem],
    *,
    corpus: str,
    golden: str,
    settings: Settings | None = None,
    cache: EmbeddingCache | None = None,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """The A/B `results.json` document: the sweep document plus `comparison`."""
    run = await run_sweep(
        spec,
        docs,
        items,
        settings=settings or offline_settings(spec.embedding_models[0]),
        llm=FakeLLM(),
        cache=cache,
        progress=progress,
    )
    document = report.build_document(run, corpus=corpus, golden=golden)
    selected = [d for d in docs if d.name in run.documents]
    document["kind"] = "contextual_ab"
    document["comparison"] = {
        **compare_contextual(document["configs"]),
        "context_sources": await context_sources(spec, selected),
    }
    return document
