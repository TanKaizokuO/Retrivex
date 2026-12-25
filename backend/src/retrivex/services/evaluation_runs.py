"""Stored evaluation runs (F-EVL-09) and benchmark runs (X-BEN-03): records, jobs and runners.

`evaluation.run` scores one pipeline config (and optionally a comparison config on the same items)
against a dataset: every item goes through the query service on the Postgres backend (optionally
generation and the answer judge), is scored by `evaluation.runner` (span-based relevance, the same
item metrics as the sweep) and stored as an `EvaluationResult`. `benchmark.run` runs
`bench.sweep.run_sweep` over the project's ready documents and stores the results document.

One claim model (the server's configured LLM unless the run names one) and one relevancy embedder
(the project's embedding model) grade every side of a run, so the sides are comparable; the run's
summary says which. Retrieval is ranked to `runner.SCORE_DEPTH` for scoring where that changes
nothing the pipeline returns or generates from. Answer metrics and judge scores of unanswerable
items are averaged apart from the answerable ones.

A request that cannot run at all (unknown method, unavailable reranker or model) fails the whole
evaluation with that error; a provider failure on one item (the reranker's too) is recorded on that
item and the run continues. A step that only degraded (augmentation, rerank, answer, judge) is kept
on the item's row and counted per side in the run's summary.
Nothing here logs questions, answers or chunk text.
"""

import asyncio
import logging
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import anyio.to_thread
from pydantic import ValidationError
from sqlalchemy import Text, cast, delete, func, literal, select, update
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.bench import report
from retrivex.bench.config import RerankerSpec, RetrieverSpec, SweepError, SweepSpec
from retrivex.bench.golden import ChunkRange, CorpusDoc, GoldenItem, resolve_items
from retrivex.bench.sweep import (
    EmbeddingCache,
    SweepProgress,
    prepare_items,
    relevant_result_counts,
    run_sweep,
)
from retrivex.chunking.base import ChunkConfig
from retrivex.config import Settings
from retrivex.db.models.chunk import Chunk
from retrivex.db.models.dataset import TestDataset
from retrivex.db.models.document import Document
from retrivex.db.models.evaluation import Evaluation, EvaluationResult
from retrivex.db.models.job import TERMINAL_STATUSES, Job
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
from retrivex.evaluation import runner
from retrivex.evaluation.schemas import MetricResult
from retrivex.generation.prompts import passage_as_sent
from retrivex.jobs import queue
from retrivex.jobs.worker import JobCancelledError, JobContext, register
from retrivex.providers.allowlist import check_embedding_model, check_llm_model
from retrivex.providers.errors import (
    REASON_MISSING_KEY,
    REASON_NOT_CONFIGURED,
    REASON_NOT_INSTALLED,
    REASON_UNKNOWN_MODEL,
    REASON_UNSUPPORTED,
    ProviderError,
    ProviderUnavailable,
)
from retrivex.providers.llm.base import get_llm
from retrivex.rerank import registry as rerank_registry
from retrivex.rerank.base import RerankerError, RerankerFailed
from retrivex.retrieval.base import RetrievalError, RetrievedChunk
from retrivex.retrieval.pg_backend import PgSearchBackend
from retrivex.safe_errors import describe_database_error, is_database_error
from retrivex.schemas.evaluate import ContextChunk, EvaluateItem
from retrivex.schemas.evaluations import BenchmarkCreate, EvaluationConfig, EvaluationCreate
from retrivex.schemas.pipeline_test import PipelineConfig
from retrivex.services import (
    call_estimates,
    chunking_service,
    evaluation_service,
    pipeline_test,
    query_service,
    text_limits,
)
from retrivex.services.dataset_service import (
    evidence_documents,
    project_corpus,
    refuse_ambiguous,
    stored_items,
)
from retrivex.services.evaluation_service import Tools

logger = logging.getLogger(__name__)

EVALUATION_KIND = "evaluation.run"
BENCHMARK_KIND = "benchmark.run"
MAX_ERROR_CHARS = 2000
ANSWER_METRICS = ("faithfulness", "answer_relevancy")
DEFAULT_SWEEP_NAME = "project-default"
# Queued or running benchmarks of one user: one leaves a worker slot for everybody else.
MAX_ACTIVE_BENCHMARKS = 1


def default_sweep() -> SweepSpec:
    """The sweep run when a benchmark request names none: one chunker, three retrievers."""
    return SweepSpec(
        name=DEFAULT_SWEEP_NAME,
        chunkers=[ChunkConfig(method="recursive", chunk_size=512, overlap=50)],
        retrievers=[RetrieverSpec(name=n) for n in ("semantic", "keyword", "hybrid")],
        rerankers=[RerankerSpec()],
    )


def _describe(exc: BaseException) -> str:
    if is_database_error(exc):
        return describe_database_error(exc)
    message = getattr(exc, "message", None) or str(exc)
    return f"{type(exc).__name__}: {message}"[:MAX_ERROR_CHARS]


def _now() -> datetime:
    return datetime.now(UTC)


# -- creating runs ------------------------------------------------------------------------------


async def _check_dataset(session: AsyncSession, project: Project, dataset: TestDataset) -> None:
    if dataset.project_id is not None and dataset.project_id != project.id:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "The dataset belongs to another project",
            details={"reason": "dataset_project_mismatch"},
        )
    if not dataset.items:
        raise AppError(
            ErrorCode.BAD_REQUEST, "The dataset has no items", details={"reason": "empty_dataset"}
        )


async def _check_project_ready(session: AsyncSession, project: Project) -> None:
    chunks = (
        await session.execute(
            select(func.count()).select_from(Chunk).where(Chunk.project_id == project.id)
        )
    ).scalar_one()
    if not chunks:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "The project has no chunks: chunk and embed its documents first",
            details={"reason": "no_chunks"},
        )


async def _create_run(
    session: AsyncSession,
    user: User,
    run: Evaluation,
    kind: str,
    total: int,
    options: Mapping[str, Any] | None = None,
) -> Evaluation:
    """Persist `run` and its job in one transaction (the job id is stored on the row)."""
    session.add(run)
    await session.flush()
    job = await queue.enqueue(
        session,
        owner_id=user.id,
        kind=kind,
        payload={"evaluation_id": str(run.id), **(options or {})},
        max_attempts=1,
        commit=False,
    )
    run.job_id = job.id
    run.total_queries = total
    await session.commit()
    return run


async def enqueue_evaluation(
    session: AsyncSession,
    settings: Settings,
    user: User,
    project: Project,
    dataset: TestDataset,
    body: EvaluationCreate,
) -> Evaluation:
    """Create a `pending` evaluation and queue `evaluation.run`. 400 when the dataset is empty or
    belongs to another project, or the project has no chunks."""
    await _check_dataset(session, project, dataset)
    await _check_project_ready(session, project)
    await text_limits.require_text_size(session, settings, project.id, action="evaluate")
    corpus = await project_corpus(session, project.id)
    refuse_ambiguous(evidence_documents(stored_items(dataset)), corpus.ambiguous)
    sides = 2 if body.comparison_config is not None else 1
    run = Evaluation(
        owner_id=user.id,
        project_id=project.id,
        dataset_id=dataset.id,
        name=body.name,
        kind="evaluation",
        status="pending",
        config=body.config.model_dump(mode="json"),
        comparison_config=(
            body.comparison_config.model_dump(mode="json") if body.comparison_config else None
        ),
    )
    options = {"grader_model": body.grader_model} if body.grader_model else None
    total = len(dataset.items) * sides
    return await _create_run(session, user, run, EVALUATION_KIND, total, options)


async def enqueue_benchmark(
    session: AsyncSession,
    settings: Settings,
    user: User,
    project: Project,
    dataset: TestDataset,
    body: BenchmarkCreate,
) -> Evaluation:
    """Create a `pending` benchmark and queue `benchmark.run`. The dataset's evidence is resolved
    against the project's documents here, so a golden set that does not fit is a 400, not a failed
    run."""
    await _check_dataset(session, project, dataset)
    spec = body.sweep or default_sweep()
    await text_limits.require_benchmark_size(session, settings, project.id, spec)
    docs, ambiguous = await _corpus_docs(session, project.id)
    if not docs:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "The project has no ready documents",
            details={"reason": "no_documents"},
        )
    items = stored_items(dataset)
    _refuse_ambiguous_sweep(spec, items, ambiguous)
    try:
        await anyio.to_thread.run_sync(prepare_items, spec, docs, items)
    except SweepError as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST, str(exc), details={"reason": "dataset_does_not_fit"}
        ) from exc
    await _check_benchmark_slot(session, user)
    run = Evaluation(
        owner_id=user.id,
        project_id=project.id,
        dataset_id=dataset.id,
        name=body.name,
        kind="benchmark",
        status="pending",
        config={"sweep": spec.model_dump(mode="json")},
    )
    return await _create_run(session, user, run, BENCHMARK_KIND, spec.size)


async def _check_benchmark_slot(session: AsyncSession, user: User) -> None:
    """409 when the user has `MAX_ACTIVE_BENCHMARKS` queued or running. The user's row stays
    locked until the new job is committed, so two requests cannot both pass."""
    await session.execute(select(User.id).where(User.id == user.id).with_for_update(key_share=True))
    active = (
        (
            await session.execute(
                select(Job.id).where(
                    Job.owner_id == user.id,
                    Job.kind == BENCHMARK_KIND,
                    Job.status.in_(queue.ACTIVE_STATUSES),
                )
            )
        )
        .scalars()
        .all()
    )
    if len(active) >= MAX_ACTIVE_BENCHMARKS:
        raise AppError(
            ErrorCode.ALREADY_EXISTS,
            "A benchmark of yours is already queued or running; wait for it or cancel it",
            details={"resource": "job", "id": str(active[0])},
        )


async def delete_run(session: AsyncSession, run: Evaluation) -> None:
    """Delete the run and its results; an active job of the run is cancelled first."""
    if run.job_id is not None:
        job = await session.get(Job, run.job_id)
        if job is not None and job.status not in TERMINAL_STATUSES:
            await queue.cancel(session, job)
    await session.delete(run)
    await session.commit()


# -- what a run will cost ------------------------------------------------------------------------


def check_run_models(settings: Settings, config: EvaluationConfig) -> None:
    """422 before queueing for a model the server does not offer."""
    check_embedding_model(settings, config.retrieval.embedding_model)
    if config.generation is not None:
        check_llm_model(settings, config.generation.model)
    if config.rerank.method and config.rerank.method.startswith("llm_"):
        check_llm_model(settings, config.rerank.model)


def evaluation_calls(
    settings: Settings, project: Project, items: int, config: EvaluationConfig
) -> int:
    """About how many paid calls one side of an evaluation makes."""
    if not call_estimates.anything_paid(settings):
        return 0
    params = pipeline_test.query_params_from_config("q", config.retrieval, config.rerank)
    per_item = call_estimates.query_calls(settings, None, project, params)
    if config.generation is not None:
        llm = call_estimates.paid_llm(settings)
        embed = call_estimates.paid_embedding(
            settings, chunking_service.resolve_embedding_model(project, None, settings)
        )
        # answer and judge, two claim metrics, relevancy
        per_item += llm * (2 if config.judge else 1)
        per_item += 2 * llm * (1 + call_estimates.UNSEEN_CLAIMS) + 2 * embed
    return items * per_item


def benchmark_calls(settings: Settings, spec: SweepSpec, items: int) -> int:
    """About how many paid calls a sweep makes: index and query embeddings, then per cell the
    reranking and augmentation of every question."""
    llm = call_estimates.paid_llm(settings)
    for reranker in spec.rerankers:
        if reranker.name.startswith("llm_"):
            check_llm_model(settings, reranker.model)
    total = 0
    for model in spec.embedding_models:
        check_embedding_model(settings, model)
        total += len(spec.chunkers) * call_estimates.paid_embedding(settings, model) * (1 + items)
    per_query = 0
    for reranker in spec.rerankers:
        if not reranker.enabled:
            continue
        try:
            calls = call_estimates.rerank_calls(
                settings,
                None,
                reranker.name,
                reranker.model,
                dict(reranker.parameters),
                spec.candidates,
            )
        except (RerankerError, ProviderUnavailable):
            continue  # the sweep reports these cells as failed; they call nothing
        per_query += len(spec.retrievers) * calls
    for retriever in spec.retrievers:
        names = (retriever.name, retriever.params.get("base_method"))
        if {"hyde", "multi_query", "query_expansion"} & set(names):
            per_query += llm * len(spec.rerankers)
    return total + len(spec.chunkers) * len(spec.embedding_models) * items * per_query


# -- shared helpers -----------------------------------------------------------------------------


async def _mark_failed(ctx: JobContext, evaluation_id: uuid.UUID, error: str) -> None:
    async with ctx.sessionmaker() as session:
        run = await session.get(Evaluation, evaluation_id)
        if run is not None and run.status in ("pending", "running"):
            run.status = "failed"
            run.error = error[:MAX_ERROR_CHARS]
            run.completed_at = _now()
            await session.commit()


async def _corpus_docs(
    session: AsyncSession, project_id: uuid.UUID
) -> tuple[list[CorpusDoc], frozenset[str]]:
    """The project's ready documents with extracted text, and the filenames that different
    documents share. Identical copies are one document; the later ones of a shared name are kept
    as `name (copy 2).ext`, so the sweep searches every document."""
    rows = list(
        (
            await session.execute(
                select(Document)
                .where(
                    Document.project_id == project_id,
                    Document.status == "ready",
                    Document.extracted_text.is_not(None),
                )
                .order_by(Document.original_filename, Document.created_at, Document.id)
            )
        ).scalars()
    )
    taken = {doc.original_filename for doc in rows}
    docs: dict[str, CorpusDoc] = {}
    texts: dict[str, set[str]] = {}  # original filename -> its distinct texts
    for doc in rows:
        original = doc.original_filename
        seen = texts.setdefault(original, set())
        if not doc.extracted_text or doc.extracted_text in seen:
            continue
        seen.add(doc.extracted_text)
        name, number = original, 1
        while name in docs or (number > 1 and name in taken):
            number += 1
            stem, dot, extension = original.rpartition(".")
            suffix = f" (copy {number})"
            name = f"{stem}{suffix}.{extension}" if dot else original + suffix
        docs[name] = CorpusDoc(
            name=name,
            group=doc.file_type,
            title=name,
            text=doc.extracted_text,
            metadata={**doc.doc_metadata, "file_type": doc.file_type},
        )
    ambiguous = frozenset(name for name, distinct in texts.items() if len(distinct) > 1)
    return list(docs.values()), ambiguous


def _refuse_ambiguous_sweep(
    spec: SweepSpec, items: list[GoldenItem], ambiguous: frozenset[str]
) -> None:
    """400 when the sweep or its evidence names a file that does not say which document."""
    refuse_ambiguous([*evidence_documents(items), *(spec.documents or ())], ambiguous)


async def _load(
    ctx: JobContext, session: AsyncSession, evaluation_id: uuid.UUID
) -> tuple[Evaluation, Project, TestDataset] | None:
    run = await session.get(Evaluation, evaluation_id)
    if run is None:
        return None
    project = await session.get(Project, run.project_id)
    dataset = await session.get(TestDataset, run.dataset_id) if run.dataset_id else None
    if project is None or dataset is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "The project or the dataset of this run no longer exists",
            details={"reason": "missing_input"},
        )
    return run, project, dataset


@queue.on_abandoned(EVALUATION_KIND)
@queue.on_abandoned(BENCHMARK_KIND)
async def _settle_evaluation(
    session: AsyncSession, job_id: uuid.UUID, payload: dict[str, Any], reason: str
) -> None:
    """The job ended without the handler: the run must not stay `pending` or `running`."""
    try:
        evaluation_id = uuid.UUID(str(payload["evaluation_id"]))
    except (KeyError, ValueError):
        return
    error = "Cancelled" if reason == "cancelled" else "The job stopped before the run finished"
    await session.execute(
        update(Evaluation)
        .where(Evaluation.id == evaluation_id, Evaluation.status.in_(("pending", "running")))
        .values(status="failed", error=error, completed_at=_now())
    )


# -- evaluation.run -----------------------------------------------------------------------------


@register(EVALUATION_KIND)
async def run_evaluation(ctx: JobContext) -> dict[str, Any] | None:
    """Payload `{evaluation_id}`. Result: `{evaluation_id, status, completed_queries,
    error_items}`. Any failure marks the evaluation `failed` with the reason before it propagates
    (the job has one attempt)."""
    evaluation_id = uuid.UUID(str(ctx.payload["evaluation_id"]))
    try:
        return await _run_evaluation(ctx, evaluation_id)
    except JobCancelledError:
        await _mark_failed(ctx, evaluation_id, "Cancelled")
        raise
    except Exception as exc:  # recorded on the evaluation, then the job fails with it
        await _mark_failed(ctx, evaluation_id, _describe(exc))
        raise


def _answer_names(config: EvaluationConfig) -> list[str]:
    return [*ANSWER_METRICS, "context_recall"] if config.generation is not None else []


async def _relevant_counts(
    session: AsyncSession,
    settings: Settings,
    project: Project,
    items: list[GoldenItem],
    cfg: EvaluationConfig,
    evidence_names: Mapping[uuid.UUID, str],
) -> dict[str, int]:
    """For each answerable item, how many results a perfect ranking of `cfg`'s retriever could
    hold: chunks of the project's index, or windows for the window strategies."""
    documents = (
        await session.execute(
            select(Document.id, Document.extracted_text).where(Document.project_id == project.id)
        )
    ).all()
    names = {row.id: evidence_names.get(row.id, "") for row in documents}
    chunks = (
        await session.execute(
            select(Chunk.id, Chunk.document_id, Chunk.start_char, Chunk.end_char).where(
                Chunk.project_id == project.id
            )
        )
    ).all()
    retrieval = cfg.retrieval
    name, _, base = query_service.plan_method(retrieval.method, retrieval.augmentation)
    model_id, dim = query_service.resolve_model(project, retrieval.embedding_model, settings)
    return await relevant_result_counts(
        PgSearchBackend(session, project.id, model_id, dim),
        ids=[row.id for row in chunks],
        names=names,
        documents={row.id: row.extracted_text or "" for row in documents},
        ranges=[
            ChunkRange(names.get(row.document_id, ""), row.start_char, row.end_char)
            for row in chunks
        ],
        retriever={
            "name": name,
            "params": {
                "base_method": base,
                "children": retrieval.children,
                "window": retrieval.window,
                "parent_size": retrieval.parent_size,
            },
        },
        items=items,
    )


INDEX_CHANGED_ERROR = (
    "The project's index changed while the evaluation ran (re-chunked, or a document deleted), "
    "so its items were not scored against one index; run it again"
)


async def _index_fingerprint(session: AsyncSession, project_id: uuid.UUID) -> str:
    """Changes whenever a chunk of the project is added or removed."""
    ids = func.string_agg(cast(Chunk.id, Text), aggregate_order_by(literal(","), Chunk.id))
    digest = await session.scalar(select(func.md5(ids)).where(Chunk.project_id == project_id))
    return str(digest)


class _Tally:
    """What one side's items (those without an error) actually covered."""

    COUNTS = (
        "degraded_items",  # a retrieval leg or the query augmentation did not run
        "partial_rerank_items",  # some candidates kept their order
        "unanswered_items",  # no generated answer (generation configured)
        "unjudged_items",  # no judge scores (judge configured)
        "metric_problem_items",  # an answer metric was skipped or failed
        "claim_fallback_items",  # claims came from a sentence split, not from the model
        "claims_truncated_items",  # only the first claims of a text were checked
    )

    def __init__(self, cfg: EvaluationConfig) -> None:
        self.generates = cfg.generation is not None
        self.judges = cfg.judge
        self.counts = dict.fromkeys(self.COUNTS, 0)
        self.scored: dict[str, set[str]] = {}  # metric -> ids of the answerable items that have it
        self.unanswerable: dict[str, set[str]] = {}  # the same for the unanswerable ones
        self.depth: int | None = None  # the shallowest ranking an item was scored on

    def add(
        self,
        item_id: str,
        scores: Mapping[str, float],
        info: Mapping[str, Any],
        answerable: bool,
    ) -> None:
        flags = {
            "degraded_items": info.get("retrieval_status") != "ok"
            or info.get("augmentation_status", "ok") != "ok",
            "partial_rerank_items": info.get("rerank_status", "ok") != "ok",
            "unanswered_items": self.generates and info.get("answer_status") != "ok",
            "unjudged_items": self.judges and info.get("judge_status") != "ok",
            "metric_problem_items": "answer_metric_problems" in info,
            "claim_fallback_items": "fallback" in info.get("claim_source", {}).values(),
            "claims_truncated_items": bool(info.get("claims_truncated")),
        }
        for name, flagged in flags.items():
            self.counts[name] += bool(flagged)
        scored = self.scored if answerable else self.unanswerable
        for metric in scores:
            scored.setdefault(metric, set()).add(item_id)
        if (depth := info.get("ranked_depth")) is not None:
            self.depth = depth if self.depth is None else min(self.depth, depth)


def _coverage(tallies: Mapping[str, _Tally]) -> dict[str, Any]:
    """The summary's counts per side: degraded or missing steps, the number of items behind each
    mean, and (`uneven_metrics`) the compared means that are over different items."""
    out: dict[str, Any] = {
        name: {side: tally.counts[name] for side, tally in tallies.items()}
        for name in _Tally.COUNTS
    }
    out["metric_items"] = {
        side: {metric: len(ids) for metric, ids in sorted(tally.scored.items())}
        for side, tally in tallies.items()
    }
    out["unanswerable_metric_items"] = {
        side: {metric: len(ids) for metric, ids in sorted(tally.unanswerable.items())}
        for side, tally in tallies.items()
    }
    out["ranked_depth"] = {side: tally.depth for side, tally in tallies.items()}
    primary, comparison = tallies["primary"], tallies.get("comparison")
    out["uneven_metrics"] = (
        []
        if comparison is None
        else sorted(
            metric
            for metric in primary.scored.keys() | comparison.scored.keys()
            if primary.scored.get(metric) != comparison.scored.get(metric)
        )
    )
    return out


def _answer_scores(
    results: list[MetricResult],
) -> tuple[dict[str, float], dict[str, str]]:
    scores = {r.name: round(r.value, runner.SCORE_DIGITS) for r in results if r.value is not None}
    problems = {r.name: f"{r.status}: {r.reason}" for r in results if r.status != "ok"}
    return scores, problems


async def _run_evaluation(ctx: JobContext, evaluation_id: uuid.UUID) -> dict[str, Any] | None:
    settings = ctx.settings
    async with ctx.sessionmaker() as session:
        loaded = await _load(ctx, session, evaluation_id)
        if loaded is None:
            return {"evaluation_id": str(evaluation_id), "status": "deleted"}
        run, project, dataset = loaded
        config = EvaluationConfig.model_validate(run.config)
        sides: list[tuple[str, EvaluationConfig]] = [("primary", config)]
        if run.comparison_config is not None:
            sides.append(("comparison", EvaluationConfig.model_validate(run.comparison_config)))

        golden = stored_items(dataset)
        # Again: documents can have been added while the run waited.
        await text_limits.require_text_size(session, settings, project.id, action="evaluate")
        corpus = await project_corpus(session, project.id)
        refuse_ambiguous(evidence_documents(golden), corpus.ambiguous)
        resolution = await anyio.to_thread.run_sync(resolve_items, golden, corpus.texts)
        items = resolution.items
        # The items and the relevant counts are fixed for this index.
        index = await _index_fingerprint(session, project.id)
        # Relevance goes by document id: only the documents the spans were resolved in count.
        names = corpus.names_by_id()
        relevant = {
            side: await _relevant_counts(session, settings, project, items, cfg, names)
            for side, cfg in sides
        }

        await session.execute(
            delete(EvaluationResult).where(EvaluationResult.evaluation_id == run.id)
        )
        run.status = "running"
        run.error = None
        run.started_at = _now()
        run.completed_at = None
        run.progress = 0
        run.completed_queries = 0
        run.total_latency_ms = 0
        run.total_cost_usd = Decimal(0)
        run.total_queries = len(items) * len(sides)
        await session.commit()
        await ctx.set_progress(1, "Running")

        # Model clients for the answer metrics are built first, so a model that is not configured
        # fails the run before any item is spent. One pair grades every side.
        tools: Tools | None = None
        if any(cfg.generation is not None for _, cfg in sides):
            tools = evaluation_service.build_tools(
                settings,
                [*ANSWER_METRICS, "context_recall"],
                model=ctx.payload.get("grader_model"),
                embedding_model=chunking_service.resolve_embedding_model(project, None, settings),
            )
        grading = None if tools is None else _grading(tools)

        rows: dict[str, list[dict[str, float]]] = {side: [] for side, _ in sides}
        unanswerable_rows: dict[str, list[dict[str, float]]] = {side: [] for side, _ in sides}
        errors: dict[str, int] = {side: 0 for side, _ in sides}
        tallies = {side: _Tally(cfg) for side, cfg in sides}
        first_error: dict[str, str] = {}
        unpriced = 0
        unanswerable_top1: list[float] = []
        total_cost = Decimal(0)
        total_latency = 0
        done = 0
        total = run.total_queries
        index_changed = False

        for side, cfg in sides:
            for item in items:
                await ctx.raise_if_cancelled()
                index_changed = index != await _index_fingerprint(session, project.id)
                if index_changed:
                    break
                started = time.perf_counter()
                result = await _run_item(
                    session,
                    ctx,
                    project,
                    item,
                    cfg,
                    tools if cfg.generation is not None else None,
                    relevant[side].get(item.id, 0),
                    names,
                )
                latency = round((time.perf_counter() - started) * 1000)
                if result.error is not None:  # the rollback expired the loaded rows
                    await session.refresh(run)
                    await session.refresh(project)
                row = result.to_row(run.id, side, item, latency)
                session.add(row)
                if result.error is not None:
                    errors[side] += 1
                    first_error.setdefault(side, result.error)
                else:
                    (rows if item.answerable else unanswerable_rows)[side].append(row.scores)
                    tallies[side].add(item.id, row.scores, row.metrics, item.answerable)
                    top1 = row.metrics.get("top1_score")
                    if side == "primary" and not item.answerable and top1 is not None:
                        unanswerable_top1.append(float(top1))
                if result.cost_usd is None and result.error is None:
                    unpriced += 1
                total_cost += Decimal(str(result.cost_usd or 0))
                total_latency += latency
                done += 1
                run.completed_queries = done
                run.total_latency_ms = total_latency
                run.total_cost_usd = total_cost
                run.progress = min(99, int(100 * done / max(total, 1)))
                await session.commit()
                await ctx.set_progress(run.progress, f"{done}/{total}")
            if index_changed:
                break

        index_changed = index_changed or index != await _index_fingerprint(session, project.id)
        # Held until the commit, so a cancel cannot fall between the check and the final write.
        if not await queue.lock_lease(session, ctx.job_id, ctx.lease):
            await session.rollback()
            raise JobCancelledError(str(ctx.job_id))
        if index_changed:
            run.status = "failed"
            run.error = INDEX_CHANGED_ERROR
            run.summary = {"items": len(items), "index_changed": True}
            run.completed_at = _now()
            await session.commit()
            raise AppError(ErrorCode.BAD_REQUEST, INDEX_CHANGED_ERROR)
        run.aggregate_scores = runner.aggregate(rows["primary"])
        run.comparison_scores = (
            runner.aggregate(rows["comparison"]) if "comparison" in rows else None
        )
        run.summary = {
            "items": len(items),
            "answerable": sum(1 for i in items if i.answerable),
            "unanswerable": sum(1 for i in items if not i.answerable),
            "unresolved_evidence": len(resolution.unresolved),
            "error_items": dict(errors),
            "unpriced_items": unpriced,
            "unanswerable_top1_mean": (
                round(sum(unanswerable_top1) / len(unanswerable_top1), runner.SCORE_DIGITS)
                if unanswerable_top1
                else None
            ),
            "label_sources": _label_sources(items),
            "generation": {side: cfg.generation is not None for side, cfg in sides},
            "unanswerable_scores": {
                side: runner.aggregate(unanswerable_rows[side]) for side, _ in sides
            },
            "priced_cost_usd": float(total_cost),
            **({} if grading is None else {"grading": grading}),
            **_coverage(tallies),
        }
        all_failed = errors["primary"] == len(items) or (
            "comparison" in errors and errors["comparison"] == len(items)
        )
        run.completed_at = _now()
        if all_failed:
            side = "primary" if errors["primary"] == len(items) else "comparison"
            run.status = "failed"
            run.error = f"Every item failed on the {side} config: {first_error.get(side, '?')}"[
                :MAX_ERROR_CHARS
            ]
        else:
            run.status = "completed"
            run.progress = 100
        await session.commit()
        logger.info(
            "evaluation finished",
            extra={"evaluation_id": str(run.id), "status": run.status, "items": len(items)},
        )
        if run.status == "failed":
            raise AppError(ErrorCode.BAD_REQUEST, run.error or "Evaluation failed")
        return {
            "evaluation_id": str(run.id),
            "status": run.status,
            "completed_queries": run.completed_queries,
            "error_items": dict(errors),
        }


def _grading(tools: Tools) -> dict[str, str]:
    """Who grades the answers of this run."""
    assert tools.llm is not None and tools.embedder is not None
    return {
        "llm_provider": tools.llm.provider,
        "llm_model": tools.model or tools.llm.default_model,
        "embedding_provider": tools.embedder.provider,
        "embedding_model": tools.embedder.model_id,
    }


def _label_sources(items: list[GoldenItem]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        counts[item.source] = counts.get(item.source, 0) + 1
    return counts


class _ItemRun:
    """What one item produced, before it becomes a result row."""

    def __init__(self) -> None:
        self.error: str | None = None
        self.query = ""
        self.chunk_ids: list[str] = []
        self.answer: str | None = None
        self.score = runner.RetrievalScore()
        self.answer_scores: dict[str, float] = {}
        self.info: dict[str, Any] = {}
        self.providers: dict[str, Any] = {}
        self.cost_usd: float | None = None

    def to_row(
        self, evaluation_id: uuid.UUID, side: str, item: GoldenItem, latency_ms: int
    ) -> EvaluationResult:
        return EvaluationResult(
            evaluation_id=evaluation_id,
            side=side,
            item_id=item.id,
            status="ok" if self.error is None else "error",
            error=self.error,
            query=item.question,
            expected_answer=item.answer or None,
            retrieved_chunk_ids=self.chunk_ids,
            relevant_ranks=self.score.relevant_ranks,
            generated_answer=self.answer,
            scores={**self.score.scores, **self.answer_scores},
            metrics={**self.score.info, **self.info},
            providers=self.providers,
            latency_ms=latency_ms,
            cost_usd=None if self.cost_usd is None else Decimal(str(round(self.cost_usd, 6))),
        )


# How a cascade stage that cannot be built here names itself (`rerank.cascade`).
_UNAVAILABLE = (
    "reranker_unavailable",
    REASON_MISSING_KEY,
    REASON_NOT_CONFIGURED,
    REASON_NOT_INSTALLED,
    REASON_UNKNOWN_MODEL,
    REASON_UNSUPPORTED,
)


def _cannot_run(exc: RerankerFailed) -> bool:
    """A cascade none of whose stages is available is an unavailable reranker, not a failure."""
    stages = exc.details.get("stages")
    if exc.cause != "all_stages_skipped" or not isinstance(stages, list):
        return False
    return all(str(stage.get("error") or "").startswith(_UNAVAILABLE) for stage in stages)


@dataclass(frozen=True)
class _ScoringPlan:
    query: query_service.QueryParams  # what to run
    base: str  # the retrieval strategy under any augmentation
    asked: int  # results the configured pipeline asks for
    depth: int  # results the scored ranking is asked for
    reranked: bool

    def returned(self, ranking: list[RetrievedChunk]) -> int:
        """How many of `ranking` the configured pipeline returns."""
        if self.reranked:
            return min(self.asked, len(ranking))
        return runner.returned_count(self.base, ranking, self.asked)


def _scoring_plan(params: query_service.QueryParams) -> _ScoringPlan:
    """What to run so that the ranking can be scored to `runner.SCORE_DEPTH`.

    The parameters ask for `runner.SCORE_DEPTH` results when that leaves the configured ones as
    the start of the ranking; otherwise they are unchanged. The reranker's candidates are never
    changed, so a pipeline with fewer candidates than the depth cannot reach it.
    """
    _, augmentation, base = query_service.plan_method(params.method, params.augmentation)
    rerank = params.rerank
    if rerank is None:
        asked = depth = params.top_k
        if depth < runner.SCORE_DEPTH and runner.ranking_extends(
            base, augmentation, params.fetch_k
        ):
            depth = runner.SCORE_DEPTH
            params = replace(params, top_k=depth)
        return _ScoringPlan(params, base, asked, depth, reranked=False)
    asked = keep = rerank.top_k
    if keep < runner.SCORE_DEPTH and not _reorders_by_count(rerank.method, rerank.parameters):
        keep = runner.SCORE_DEPTH
        params = replace(params, rerank=replace(rerank, top_k=keep))
    return _ScoringPlan(params, base, asked, min(keep, params.top_k), reranked=True)


def _reorders_by_count(method: str, parameters: Mapping[str, Any]) -> bool:
    """Whether keeping more results changes the order of the first ones: `lost_in_middle` places
    them by how many there are. (Cascade stages keep their own counts, whatever is asked.)"""
    try:
        name = rerank_registry.get_info(method).name
    except RerankerError:
        return False  # the reranker's own error is raised when it is built
    if name == "contextual":
        base = parameters.get("base")
        if isinstance(base, Mapping) and isinstance(base.get("method"), str):
            return _reorders_by_count(base["method"], base.get("parameters") or {})
    return name == "lost_in_middle"


def _too_long(item: GoldenItem) -> str | None:
    """Why the metrics cannot take this dataset item, or None. Checked before anything is paid
    for; the text is not repeated."""
    try:
        EvaluateItem(
            question=item.question,
            ground_truth=item.answer or None,
            context_chunks=[ContextChunk(text="-")],
        )
    except ValidationError as exc:
        names = {"question": "question", "ground_truth": "expected answer"}
        return "; ".join(
            f"the {names.get(str(e['loc'][0]), e['loc'][0])} of this item cannot be evaluated "
            f"({e['type']}, limit {e.get('ctx', {}).get('max_length')} characters)"
            for e in exc.errors()
        )
    return None


def _metric_cost(cost: float | None, results: Sequence[MetricResult]) -> float | None:
    """`cost` plus the model calls the metrics made; None when any of it is unknown."""
    for result in results:
        spent = result.details.get("cost_usd", 0.0)
        cost = None if cost is None or spent is None else cost + spent
    return cost


async def _run_item(
    session: AsyncSession,
    ctx: JobContext,
    project: Project,
    item: GoldenItem,
    cfg: EvaluationConfig,
    tools: Tools | None,
    relevant_in_index: int,
    evidence_names: Mapping[uuid.UUID, str],
) -> _ItemRun:
    out = _ItemRun()
    settings = ctx.settings
    if cfg.generation is not None and (problem := _too_long(item)) is not None:
        out.error = problem
        out.cost_usd = 0.0
        return out
    try:
        if cfg.generation is not None:
            params = pipeline_test.params_from_config(
                item.question,
                PipelineConfig(
                    retrieval=cfg.retrieval,
                    rerank=cfg.rerank,
                    generation=cfg.generation,
                    judge=cfg.judge,
                ),
            )
            plan = _scoring_plan(params.query)
            params = replace(
                params,
                query=plan.query,
                # The answer is written from what the configured pipeline returns, no deeper.
                returned=plan.returned,
                judged_by=None if tools is None else pipeline_test.Grader(model=tools.model),
            )
            piped = await pipeline_test.run_pipeline_test(session, settings, project, params)
            outcome = piped.query
        else:
            piped = None
            plan = _scoring_plan(
                pipeline_test.query_params_from_config(item.question, cfg.retrieval, cfg.rerank)
            )
            outcome = await query_service.run_query(session, settings, project, plan.query)
    except (ProviderError, RerankerFailed) as exc:  # a call failed on this item; the run goes on
        await session.rollback()
        if isinstance(exc, RerankerFailed) and _cannot_run(exc):
            raise
        out.error = _describe(exc)
        return out
    except (RetrievalError, RerankerError, AppError):
        await session.rollback()
        raise  # the config cannot run: the evaluation fails with this error

    ranking = outcome.chunks
    returned, depth = plan.returned(ranking), plan.depth
    # A reranker that keeps fewer than asked (a cascade's last stage) ends the ranking there.
    if outcome.rerank is not None and len(ranking) < min(depth, len(outcome.candidates)):
        depth = len(ranking)
    out.chunk_ids = [str(c.chunk_id) for c in ranking[:returned]]
    out.score = runner.score_retrieval(
        item,
        ranking,
        evidence_names,
        relevant_in_index,
        rerank_kind=outcome.rerank.score_kind if outcome.rerank is not None else None,
        returned=returned,
        depth=depth,
    )
    out.cost_usd = outcome.trace.cost_usd
    out.providers = {"embedding": outcome.embedding_provider}
    out.info["retrieval_status"] = outcome.result.status
    if outcome.augmentation is not None:
        out.info["augmentation_status"] = outcome.augmentation.status
        if outcome.augmentation.error:
            out.info["augmentation_error"] = outcome.augmentation.error
    if outcome.rerank is not None:
        out.providers["rerank"] = outcome.rerank.provider
        out.info["rerank_status"] = outcome.rerank.status
        if outcome.rerank.error:
            out.info["rerank_error"] = outcome.rerank.error
    if piped is None or tools is None:
        return out

    out.answer = piped.answer.text if piped.answer.status == "ok" else None
    out.providers["llm"] = piped.answer.provider
    out.info["answer_status"] = piped.answer.status
    if piped.answer.error:
        out.info["answer_error"] = piped.answer.error
    if piped.answer.status == "ok" and piped.context:
        assert cfg.generation is not None
        names = [*ANSWER_METRICS, *(["context_recall"] if item.answer.strip() else [])]
        # The claim metrics read the passages as the answer model got them, cut included.
        chars = cfg.generation.context_chars
        results = await evaluation_service.evaluate_item(
            EvaluateItem(
                question=item.question,
                answer=piped.answer.text,
                context_chunks=[
                    ContextChunk(text=passage_as_sent(c.text, chars) or " ") for c in piped.context
                ],
                ground_truth=item.answer or None,
            ),
            names,
            tools,
            len(piped.context),
        )
        out.answer_scores, problems = _answer_scores(results)
        out.cost_usd = _metric_cost(out.cost_usd, results)
        if problems:
            out.info["answer_metric_problems"] = problems
        sources = {
            r.name: r.details["claim_source"] for r in results if "claim_source" in r.details
        }
        if sources:
            out.info["claim_source"] = sources
        if truncated := [r.name for r in results if r.details.get("claims_truncated")]:
            out.info["claims_truncated"] = truncated
        assert tools.llm is not None and tools.embedder is not None
        out.providers["grader"] = tools.llm.provider
        out.providers["relevancy_embedding"] = tools.embedder.provider
    judged = piped.judge
    out.info["judge_status"] = judged.status
    if judged.status == "ok" and judged.scores is not None:
        out.answer_scores.update(
            judge_relevance=float(judged.scores.relevance),
            judge_faithfulness=float(judged.scores.faithfulness),
            judge_completeness=float(judged.scores.completeness),
        )
        out.providers["judge"] = judged.provider
    return out


# -- benchmark.run ------------------------------------------------------------------------------


@register(BENCHMARK_KIND)
async def run_benchmark(ctx: JobContext) -> dict[str, Any] | None:
    """Payload `{evaluation_id}`. Result: `{evaluation_id, status, cells, failed_cells}`. Any
    failure marks the row `failed` with the reason before it propagates."""
    evaluation_id = uuid.UUID(str(ctx.payload["evaluation_id"]))
    try:
        return await _run_benchmark(ctx, evaluation_id)
    except JobCancelledError:
        await _mark_failed(ctx, evaluation_id, "Cancelled")
        raise
    except Exception as exc:  # recorded on the row, then the job fails with it
        await _mark_failed(ctx, evaluation_id, _describe(exc))
        raise


async def _run_benchmark(ctx: JobContext, evaluation_id: uuid.UUID) -> dict[str, Any] | None:
    async with ctx.sessionmaker() as session:
        loaded = await _load(ctx, session, evaluation_id)
        if loaded is None:
            return {"evaluation_id": str(evaluation_id), "status": "deleted"}
        run, project, dataset = loaded
        spec = SweepSpec.model_validate(run.config["sweep"])
        await text_limits.require_benchmark_size(session, ctx.settings, project.id, spec)
        docs, ambiguous = await _corpus_docs(session, project.id)
        items = stored_items(dataset)
        _refuse_ambiguous_sweep(spec, items, ambiguous)
        run.status = "running"
        run.error = None
        run.started_at = _now()
        run.completed_at = None
        run.progress = 0
        run.completed_queries = 0
        run.total_queries = spec.size
        run.benchmark_results = None
        await session.commit()
        project_name, dataset_name = project.name, dataset.name
    await ctx.set_progress(1, "Running")
    selected, resolved = await anyio.to_thread.run_sync(prepare_items, spec, docs, items)

    main_loop = asyncio.get_running_loop()
    cancelled = False
    # Set when this task is cancelled (the worker is stopping): the sweep thread cannot be
    # cancelled, so it ends at its next cell.
    stopped = threading.Event()

    async def record(p: SweepProgress) -> None:
        nonlocal cancelled
        percent = min(99, int(100 * p.done / max(p.total, 1)))
        async with ctx.sessionmaker() as session:
            row = await session.get(Evaluation, evaluation_id)
            if row is not None:
                row.completed_queries = p.done
                row.progress = percent
                await session.commit()
        await ctx.set_progress(percent, f"{p.done}/{p.total} cells")
        if row is None or await ctx.is_cancelled():
            cancelled = True

    def on_progress(p: SweepProgress) -> None:  # runs in the sweep thread
        # Waited for, so that no further cell runs, and pays, after a cancel.
        if not stopped.is_set():
            recording = asyncio.run_coroutine_threadsafe(record(p), main_loop)
            while not stopped.is_set():  # a loop that is stopping may never run it
                try:
                    recording.result(timeout=0.5)
                    break
                except TimeoutError:
                    continue
        if cancelled or stopped.is_set():
            raise JobCancelledError(str(ctx.job_id))

    def sweep_thread() -> Any:
        # Its own event loop: the sweep is CPU-bound and must not starve the job heartbeat.
        async def go() -> Any:
            return await run_sweep(
                spec,
                selected,
                resolved,
                settings=ctx.settings,
                llm=get_llm(ctx.settings),
                cache=EmbeddingCache(),
                progress=on_progress,
            )

        return asyncio.run(go())

    try:
        sweep_run = await anyio.to_thread.run_sync(sweep_thread)
    except asyncio.CancelledError:
        stopped.set()
        raise
    await ctx.raise_if_cancelled()

    document = await anyio.to_thread.run_sync(
        lambda: report.build_document(
            sweep_run, corpus=f"project: {project_name}", golden=f"dataset: {dataset_name}"
        )
    )
    configs = document["configs"]
    failed = sum(1 for c in configs if c["status"] != "ok")
    ranked = report.ranked(configs)
    best = ranked[0] if ranked else None
    async with ctx.sessionmaker() as session:
        if not await queue.lock_lease(session, ctx.job_id, ctx.lease):
            raise JobCancelledError(str(ctx.job_id))
        row = await session.get(Evaluation, evaluation_id)
        if row is None:
            return {"evaluation_id": str(evaluation_id), "status": "deleted"}
        row.benchmark_results = document
        row.completed_queries = len(configs)
        row.completed_at = _now()
        row.aggregate_scores = dict(best["metrics"]) if best else {}
        row.summary = {
            "cells": len(configs),
            "failed_cells": failed,
            "best_config": {"id": best["id"], "label": best["label"]} if best else None,
            "documents": len(sweep_run.documents),
            "golden_counts": sweep_run.golden_counts,
            "llm_provider": document["environment"]["llm_provider"],
            "embedding_providers": document["environment"]["embedding_providers"],
            "label_source": document["environment"]["label_source"],
        }
        if best is None:
            first = next((c.get("error") for c in configs if c.get("error")), "no cell ran")
            row.status = "failed"
            row.error = f"Every cell failed: {first}"[:MAX_ERROR_CHARS]
        else:
            row.status = "completed"
            row.progress = 100
        await session.commit()
        status, error = row.status, row.error
    if status == "failed":
        raise AppError(ErrorCode.BAD_REQUEST, error or "Benchmark failed")
    return {
        "evaluation_id": str(evaluation_id),
        "status": status,
        "cells": len(configs),
        "failed_cells": failed,
    }
