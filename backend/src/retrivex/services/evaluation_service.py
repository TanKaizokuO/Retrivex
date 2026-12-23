"""Run evaluation metrics for one item or a batch, and score chunk quality (stateless).

Which metrics run: the requested ones, or when none are requested the default set (faithfulness,
answer_relevancy) plus the label metrics (context_precision, hit_rate, mrr) when any chunk is
labelled and context_recall when a ground truth is given. A requested metric whose inputs are
missing is reported `skipped`, never dropped; a metric that fails is `error`, never 0.0. The
batch aggregate averages the `ok` values only and reports how many were skipped or errored.
Nothing here logs question, answer or chunk text.
"""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass

from retrivex.config import Settings
from retrivex.evaluation import chunk_quality, metrics
from retrivex.evaluation.metrics import INFO, METRIC_NAMES
from retrivex.evaluation.schemas import MetricResult
from retrivex.providers.allowlist import check_embedding_model, check_llm_model
from retrivex.providers.embeddings.base import Embedder, get_embedder
from retrivex.providers.llm.base import LLM, get_llm
from retrivex.schemas.evaluate import (
    AggregateOut,
    BatchItemOut,
    BatchOut,
    BatchRequest,
    EvaluateItem,
    ProvidersOut,
    QualityAverages,
    QualityItemOut,
    QualityOut,
    QualityRequest,
    RunOut,
    RunRequest,
    StatusCounts,
)

DEFAULT_LABEL_METRICS = ("context_precision", "hit_rate", "mrr")
BATCH_CONCURRENCY = 4


@dataclass
class Tools:
    """The model clients a request needs; `None` when no selected metric uses them."""

    llm: LLM | None
    embedder: Embedder | None
    model: str | None


def select_metrics(requested: list[str] | None, items: Sequence[EvaluateItem]) -> list[str]:
    """Metric names to run, in catalogue order when defaulted, in request order otherwise."""
    if requested:
        return list(requested)
    chosen = {name for name in METRIC_NAMES if INFO[name].default}
    if any(c.relevance_label is not None for item in items for c in item.context_chunks):
        chosen.update(DEFAULT_LABEL_METRICS)
    if any(i.ground_truth and i.ground_truth.strip() for i in items):
        chosen.add("context_recall")
    return [n for n in METRIC_NAMES if n in chosen]


def build_tools(
    settings: Settings,
    names: list[str],
    *,
    model: str | None,
    embedding_model: str | None,
    llm: LLM | None = None,
) -> Tools:
    """Clients for the selected metrics. A provider that is not configured raises here, before any
    model call (503); there is no fallback to another provider."""
    needs_llm = any(INFO[n].needs_llm for n in names)
    needs_embedder = any(INFO[n].needs_embedder for n in names)
    if needs_llm and llm is None:
        check_llm_model(settings, model)
    if needs_embedder:
        check_embedding_model(settings, embedding_model)
    return Tools(
        llm=(llm or get_llm(settings)) if needs_llm else None,
        embedder=get_embedder(embedding_model or settings.default_embedding_model, settings)
        if needs_embedder
        else None,
        model=model,
    )


async def evaluate_item(
    item: EvaluateItem, names: list[str], tools: Tools, top_k: int
) -> list[MetricResult]:
    """Results in the order of `names`."""
    passages = [c.text for c in item.context_chunks]
    labels = [c.relevance_label for c in item.context_chunks]

    async def one(name: str) -> MetricResult:
        match name:
            case "faithfulness":
                assert tools.llm is not None
                return await metrics.faithfulness(
                    tools.llm, item.answer, passages, model=tools.model
                )
            case "context_recall":
                assert tools.llm is not None
                return await metrics.context_recall(
                    tools.llm, item.ground_truth, passages, model=tools.model
                )
            case "answer_relevancy":
                assert tools.embedder is not None
                return await metrics.answer_relevancy(tools.embedder, item.question, item.answer)
            case _:
                return metrics.label_metric(name, labels, top_k)

    return list(await asyncio.gather(*(one(n) for n in names)))


def _scores(results: list[MetricResult]) -> dict[str, float]:
    return {r.name: r.value for r in results if r.value is not None}


def _counts(results: Sequence[MetricResult]) -> StatusCounts:
    counts = StatusCounts()
    for r in results:
        setattr(counts, r.status, getattr(counts, r.status) + 1)
    return counts


def _providers(tools: Tools) -> ProvidersOut:
    return ProvidersOut(
        llm=tools.llm.provider if tools.llm else None,
        embedding=tools.embedder.provider if tools.embedder else None,
    )


async def run_single(settings: Settings, body: RunRequest, *, llm: LLM | None = None) -> RunOut:
    item = EvaluateItem.model_validate(body.model_dump(include=set(EvaluateItem.model_fields)))
    names = select_metrics(body.metrics, [item])
    tools = build_tools(
        settings, names, model=body.model, embedding_model=body.embedding_model, llm=llm
    )
    results = await evaluate_item(item, names, tools, body.top_k)
    return RunOut(
        results=results,
        scores=_scores(results),
        counts=_counts(results),
        providers=_providers(tools),
    )


async def run_batch(settings: Settings, body: BatchRequest, *, llm: LLM | None = None) -> BatchOut:
    names = select_metrics(body.metrics, body.items)
    tools = build_tools(
        settings, names, model=body.model, embedding_model=body.embedding_model, llm=llm
    )
    gate = asyncio.Semaphore(BATCH_CONCURRENCY)

    async def run(item: EvaluateItem) -> list[MetricResult]:
        async with gate:
            return await evaluate_item(item, names, tools, body.top_k)

    per_item = await asyncio.gather(*(run(i) for i in body.items))
    aggregate: list[AggregateOut] = []
    for position, name in enumerate(names):
        column = [results[position] for results in per_item]
        values = [r.value for r in column if r.value is not None]
        aggregate.append(
            AggregateOut(
                metric=name,
                mean=round(sum(values) / len(values), 4) if values else None,
                counts=_counts(column),
                total=len(column),
            )
        )
    return BatchOut(
        items=[BatchItemOut(index=i, results=r, scores=_scores(r)) for i, r in enumerate(per_item)],
        aggregate=aggregate,
        counts=_counts([r for results in per_item for r in results]),
        providers=_providers(tools),
    )


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


async def run_chunk_quality(settings: Settings, body: QualityRequest) -> QualityOut:
    if body.include_coherence:
        check_embedding_model(settings, body.embedding_model)
    embedder = (
        get_embedder(body.embedding_model or settings.default_embedding_model, settings)
        if body.include_coherence
        else None
    )
    scored = await chunk_quality.score_chunks(
        [c.text for c in body.chunks], [c.target_size for c in body.chunks], embedder
    )
    items = [
        QualityItemOut(
            index=i,
            boundary=q.boundary,
            size=q.size,
            coherence=q.coherence,
            overall=q.overall,
            components=q.components,
        )
        for i, q in enumerate(scored)
    ]

    def column(pick: str) -> float | None:
        return _mean([v for q in scored if (v := getattr(q, pick).value) is not None])

    return QualityOut(
        items=items,
        average=QualityAverages(
            overall=_mean([q.overall for q in scored if q.overall is not None]),
            boundary=column("boundary"),
            size=column("size"),
            coherence=column("coherence"),
        ),
        coherence_counts=_counts([q.coherence for q in scored]),
        embedding_provider=embedder.provider if embedder else None,
    )
