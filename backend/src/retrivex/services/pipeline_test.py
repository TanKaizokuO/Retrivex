"""Pipeline test (F-QRY-03) and chunk judge (F-PRJ-05): retrieve, rerank, generate, judge.

Retrieval and reranking are `query_service.run_query` (one selection path); this module adds the
answer and the judge as trace stages and totals the cost. A generation failure is reported as a
failed answer and the judge is skipped (the failure text is never graded). Nothing here logs the
query, the chunks, the answer or the judge reasoning.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.config import Settings
from retrivex.db.models.chunk import Chunk
from retrivex.db.models.project import Project
from retrivex.errors import AppError, ErrorCode
from retrivex.generation.answer import AnswerResult, generate_answer
from retrivex.generation.judge import ChunkJudgement, JudgeResult, judge_answer, judge_chunks
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLM, get_llm
from retrivex.retrieval.base import RetrievalFilters, RetrievedChunk
from retrivex.schemas.pipeline_test import (
    PipelineConfig,
    PipelineGeneration,
    PipelineRerank,
    PipelineRetrieval,
)
from retrivex.schemas.query import QueryFilters
from retrivex.services import query_service
from retrivex.services.query_service import QueryOutcome, QueryParams, RerankParams

MAX_JUDGE_CHUNKS = 20
CANDIDATES_FOR_RERANK = 20  # default retrieval depth when a reranker will pick from it


@dataclass(frozen=True)
class GenerationParams:
    model: str | None
    temperature: float
    max_tokens: int
    context_chunks: int
    context_chars: int


@dataclass(frozen=True)
class Grader:
    """The model that judges when it is not the one that answers."""

    model: str | None  # None: the client's default model


@dataclass(frozen=True)
class PipelineParams:
    query: QueryParams
    generation: GenerationParams
    judge: bool = True
    judged_by: Grader | None = None  # None: the generation model judges its own answer
    # How many of the retrieved results the answer may be written from (None: all of them), for a
    # caller that retrieves deeper than the pipeline it is testing returns.
    returned: Callable[[list[RetrievedChunk]], int] | None = None


@dataclass
class PipelineOutcome:
    query: QueryOutcome
    context: list[RetrievedChunk]
    answer: AnswerResult
    judge: JudgeResult
    index: tuple[int, int, float, float]  # total, embedded, coverage %, average chunk chars
    notes: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        return "ok" if not self.notes else "partial"


def default_top_k(requested: int | None, rerank_top_k: int | None) -> int:
    """The retrieval depth: the request's `top_k`, else 5, or enough candidates for the reranker
    (`rerank_top_k` is the larger of what it keeps and what it was asked to rank)."""
    if requested is not None:
        return requested
    if rerank_top_k is None:
        return 5
    return max(CANDIDATES_FOR_RERANK, rerank_top_k)


def retrieval_filters(filters: QueryFilters | None) -> RetrievalFilters | None:
    if filters is None:
        return None
    if filters.document_ids is not None and not filters.document_ids:
        # Read as "no filter", an empty choice would search every document of the project.
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "document_ids is empty: choose documents, or leave the filter out to search all",
            details={"reason": "no_documents"},
        )
    return RetrievalFilters(
        document_ids=tuple(filters.document_ids) if filters.document_ids else None,
        file_type=filters.file_type,
        metadata=filters.metadata,
        date_after=filters.date_after,
        date_before=filters.date_before,
        min_chunk_size=filters.min_chunk_size,
    )


def query_params_from_config(
    query: str, retrieval: PipelineRetrieval, rr: PipelineRerank
) -> QueryParams:
    """The retrieval (and rerank) parameters for one question."""
    r = retrieval
    rerank = (
        RerankParams(
            method=rr.method,
            model=rr.model,
            parameters=rr.parameters,
            top_k=rr.top_k,
            candidates=rr.candidates,
        )
        if rr.method
        else None
    )
    return QueryParams(
        query=query,
        method=r.method,
        top_k=default_top_k(r.top_k, max(rr.top_k, rr.candidates or 0) if rerank else None),
        alpha=r.alpha,
        mmr_lambda=r.mmr_lambda,
        fetch_k=r.fetch_k,
        augmentation=r.augmentation,
        variants=r.variants,
        filters=retrieval_filters(r.filters),
        embedding_model=r.embedding_model,
        children=tuple(r.children) if r.children else None,
        window=r.window,
        parent_size=r.parent_size,
        rrf_k=r.rrf_k,
        rerank=rerank,
    )


def generation_params(g: PipelineGeneration) -> GenerationParams:
    return GenerationParams(
        model=g.model,
        temperature=g.temperature,
        max_tokens=g.max_tokens,
        context_chunks=g.context_chunks,
        context_chars=g.context_chars,
    )


def params_from_config(query: str, cfg: PipelineConfig) -> PipelineParams:
    """The service parameters for one question under a pipeline config."""
    return PipelineParams(
        query=query_params_from_config(query, cfg.retrieval, cfg.rerank),
        generation=generation_params(cfg.generation),
        judge=cfg.judge,
    )


async def run_pipeline_test(
    session: AsyncSession,
    settings: Settings,
    project: Project,
    params: PipelineParams,
    *,
    llm: LLM | None = None,
) -> PipelineOutcome:
    """Run the configured pipeline against `project` (the caller checked ownership).

    Errors that mean the request cannot run at all are raised (unknown method, a reranker that is
    unavailable, no model configured: 400 / 503). A step that ran and failed is reported in the
    outcome (`answer.status`, `judge.status`, `rerank.status`).
    """
    model_llm = llm or get_llm(settings)
    outcome = await query_service.run_query(session, settings, project, params.query, llm=model_llm)
    trace = outcome.trace
    base_total = trace.total_ms
    first_new = len(trace.stages)
    gen = params.generation
    retrieved = outcome.chunks
    if params.returned is not None:
        retrieved = retrieved[: params.returned(retrieved)]
    context = retrieved[: gen.context_chunks]
    notes: list[str] = []
    if outcome.result.status == "degraded":
        notes.append("retrieval degraded: " + "; ".join(outcome.result.notes))
    if outcome.rerank is not None and outcome.rerank.status != "ok":
        notes.append(f"rerank {outcome.rerank.status}: {outcome.rerank.error}")

    await session.commit()  # no connection is held while the model writes and judges
    with trace.stage("generate", context_chunks=len(context)) as stage:
        answer = await generate_answer(
            model_llm,
            params.query.query,
            context,
            model=gen.model,
            temperature=gen.temperature,
            max_tokens=gen.max_tokens,
            context_chunks=gen.context_chunks,
            max_chars=gen.context_chars,
        )
        stage.model_call(
            provider=answer.provider,
            model=answer.model,
            tokens=answer.prompt_tokens + answer.completion_tokens,
            cost_usd=answer.cost_usd,
        )
        stage.detail.update(status=answer.status, citations=len(answer.citations))
        if answer.status != "ok":
            stage.status = "failed" if answer.status == "failed" else "skipped"
            stage.detail["error"] = answer.error
            notes.append(f"answer {answer.status}: {answer.error}")

    judge = JudgeResult(status="skipped", scores=None, error="judge disabled in the config")
    if not params.judge:
        trace.skipped("judge", "judge disabled in the config")
    elif answer.status != "ok":
        judge = JudgeResult(status="skipped", scores=None, error="no answer to judge")
        trace.skipped("judge", "no answer to judge")
    else:
        with trace.stage("judge") as stage:
            judge = await judge_answer(
                model_llm,
                params.query.query,
                answer.text,
                [c.text for c in context],
                model=gen.model if params.judged_by is None else params.judged_by.model,
                max_chars=gen.context_chars,
            )
            stage.model_call(
                provider=judge.provider,
                model=judge.model,
                tokens=judge.prompt_tokens + judge.completion_tokens,
                cost_usd=judge.cost_usd,
            )
            stage.detail["status"] = judge.status
            if judge.status == "judge_failed":
                stage.status = "failed"
                stage.detail["error"] = judge.error
                notes.append(f"judge failed: {judge.error}")

    trace.total_ms = base_total + sum(s.ms for s in trace.stages[first_new:])
    index = await query_service.index_stats(session, project.id, outcome.embedding_model)
    return PipelineOutcome(
        query=outcome, context=context, answer=answer, judge=judge, index=index, notes=notes
    )


# --- chunk judge (F-PRJ-05) -------------------------------------------------------------------


def _bad_chunk(index: int, reason: str) -> AppError:
    return AppError(
        ErrorCode.BAD_REQUEST,
        f"chunks[{index}] is invalid: {reason}",
        details={"reason": "invalid_chunk", "index": index},
    )


def parse_inline_chunks(raw: list[Any]) -> list[tuple[str, float | None]]:
    """(text, score) of each `{text | content, score?}`; a missing text or a non-numeric score
    is a 400 naming the position."""
    out: list[tuple[str, float | None]] = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise _bad_chunk(i, "expected an object with 'text' or 'content'")
        text = item.get("text", item.get("content"))
        if not isinstance(text, str) or not text.strip():
            raise _bad_chunk(i, "'text' (or 'content') must be a non-empty string")
        score = item.get("score")
        if score is not None and (isinstance(score, bool) or not isinstance(score, int | float)):
            raise _bad_chunk(i, "'score' must be a number")
        out.append((text, None if score is None else float(score)))
    return out


async def load_chunks(
    session: AsyncSession, project_id: uuid.UUID, ids: list[uuid.UUID]
) -> list[tuple[str, float | None]]:
    """The text of chunks of this project, in the order of `ids`; one not in the project is 404."""
    rows = await session.execute(
        select(Chunk.id, Chunk.text).where(Chunk.project_id == project_id, Chunk.id.in_(set(ids)))
    )
    found = {row.id: row.text for row in rows}
    missing = [i for i in ids if i not in found]
    if missing:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Chunk not found",
            details={"resource": "chunk", "id": str(missing[0])},
        )
    return [(found[i], None) for i in ids]


async def run_chunk_judge(
    session: AsyncSession,
    settings: Settings,
    project: Project,
    *,
    query: str,
    chunk_ids: list[uuid.UUID] | None,
    chunks: list[Any] | None,
    model: str | None = None,
    llm: LLM | None = None,
) -> tuple[ChunkJudgement, int]:
    """(judgement, number of chunks). Empty input or both inputs is 400; a model failure is 400
    "LLM evaluation failed" (spec F-PRJ-05); `ProviderUnavailable` (no model) is 503."""
    if chunk_ids and chunks:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "Send either chunk_ids or chunks, not both",
            details={"reason": "ambiguous_input"},
        )
    if chunk_ids:
        texts = await load_chunks(session, project.id, chunk_ids)
    elif chunks:
        texts = parse_inline_chunks(chunks)
    else:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "Provide at least one chunk in chunk_ids or chunks",
            details={"reason": "no_chunks"},
        )
    if len(texts) > MAX_JUDGE_CHUNKS:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"At most {MAX_JUDGE_CHUNKS} chunks can be judged at once",
            details={"reason": "too_many_chunks", "max": MAX_JUDGE_CHUNKS},
        )
    model_llm = llm or get_llm(settings)
    await session.commit()  # no connection is held while the model is waited for
    try:
        judgement = await judge_chunks(model_llm, query, texts, model=model)
    except ProviderError as exc:
        # ProviderUnavailable is a different class and propagates as 503.
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "LLM evaluation failed",
            details={"reason": exc.reason, "provider": model_llm.provider},
        ) from exc
    return judgement, len(texts)
