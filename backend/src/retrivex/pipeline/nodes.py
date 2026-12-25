"""What each node type of a pipeline does (F-PIP-02..07): `execute` is the runner's `Execute`.

Every node opens its own short sessions (an `AsyncSession` is not shared between tasks) and reads
only the run's project and owner. Its `NodeResult` carries `output` for people, `value` for its
children and `checkpoint`, the JSON from which `load_value` rebuilds `value` for a resume.

Nothing here logs the query, chunk text or answers.
"""

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.chunking import get_spec
from retrivex.config import Settings
from retrivex.cost.pricing import CHARS_PER_TOKEN
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.errors import AppError, ErrorCode
from retrivex.generation.answer import AnswerResult, generate_answer
from retrivex.ingest.extraction import sanitize_text
from retrivex.jobs import queue
from retrivex.jobs.worker import JobCancelledError, JobContext
from retrivex.pipeline.runner import NodeResult, RunContext
from retrivex.pipeline.schema import (
    ChunkerNode,
    EmbedderNode,
    GeneratorNode,
    Node,
    PipelineGraph,
    RerankerNode,
    RetrieverNode,
    SourceNode,
    VectorStoreNode,
    children_of,
    retrieval_depth,
)
from retrivex.providers.allowlist import check_llm_model
from retrivex.providers.embeddings import catalogue
from retrivex.providers.embeddings.base import Embedder, get_embedder
from retrivex.providers.errors import ProviderUnavailable
from retrivex.providers.llm.base import LLM, get_llm
from retrivex.providers.metering import is_paid
from retrivex.rerank import registry as rerank_registry
from retrivex.retrieval.base import RetrievalFilters, RetrievedChunk
from retrivex.retrieval.pg_backend import EXACT_SCAN_MAX_ROWS
from retrivex.services import chunking_service, embedding_service, query_service
from retrivex.services.query_service import QueryParams

PREVIEW_CHARS = 200
FAILED_FILE_STATUSES = (
    chunking_service.STATUS_EXTRACTION_FAILED,
    chunking_service.STATUS_CHUNKING_FAILED,
)


@dataclass
class Retrieved:
    """The value of a retriever or reranker node."""

    chunks: list[RetrievedChunk]
    filenames: dict[uuid.UUID, str]
    embedding_model: str
    augmentation: str | None


# -- checkpoints ----------------------------------------------------------------------------------


def dump_chunks(chunks: Sequence[RetrievedChunk]) -> list[dict[str, Any]]:
    """Chunks as JSON, every field but `vector` (the strategies have stripped it already)."""
    return [
        {
            "chunk_id": str(c.chunk_id),
            "document_id": str(c.document_id),
            "text": c.text,
            "start_char": c.start_char,
            "end_char": c.end_char,
            "metadata": c.metadata,
            "score": c.score,
            "scores": c.scores,
            "rank": c.rank,
            "stage": c.stage,
            "index_text": c.index_text,
            "position": None if c.position is None else [str(c.position[0]), c.position[1]],
        }
        for c in chunks
    ]


def load_chunks(data: Sequence[dict[str, Any]]) -> list[RetrievedChunk]:
    out = []
    for item in data:
        position = item["position"]
        out.append(
            RetrievedChunk(
                chunk_id=uuid.UUID(item["chunk_id"]),
                document_id=uuid.UUID(item["document_id"]),
                text=item["text"],
                start_char=item["start_char"],
                end_char=item["end_char"],
                metadata=item["metadata"],
                score=item["score"],
                scores=item["scores"],
                rank=item["rank"],
                stage=item["stage"],
                index_text=item["index_text"],
                position=None if position is None else (uuid.UUID(position[0]), position[1]),
            )
        )
    return out


def _retrieved_checkpoint(value: Retrieved) -> dict[str, Any]:
    return {
        "chunks": dump_chunks(value.chunks),
        "filenames": {str(k): v for k, v in value.filenames.items()},
        "embedding_model": value.embedding_model,
        "augmentation": value.augmentation,
    }


def load_value(node_type: str, checkpoint: dict[str, Any]) -> Any:
    """The `NodeResult.value` of a node of this type, rebuilt from its checkpoint."""
    if node_type == "source":
        return [uuid.UUID(i) for i in checkpoint["value"]]
    if node_type in ("retriever", "reranker"):
        return Retrieved(
            chunks=load_chunks(checkpoint["chunks"]),
            filenames={uuid.UUID(k): v for k, v in checkpoint["filenames"].items()},
            embedding_model=checkpoint["embedding_model"],
            augmentation=checkpoint["augmentation"],
        )
    return checkpoint["value"]


# -- shared helpers -------------------------------------------------------------------------------


def _fail(reason: str, message: str) -> AppError:
    return AppError(ErrorCode.BAD_REQUEST, message, details={"reason": reason})


async def _project(session: AsyncSession, ctx: RunContext) -> Project:
    project = (
        await session.execute(
            select(Project).where(Project.id == ctx.project_id, Project.owner_id == ctx.owner_id)
        )
    ).scalar_one_or_none()
    if project is None:
        raise _fail("project_missing", "The project of this run no longer exists")
    return project


def _document_ids(ctx: RunContext) -> list[uuid.UUID]:
    """What the source node selected (a valid graph has one source)."""
    source = next(n for n in ctx.graph.nodes if n.type == "source")
    ids: list[uuid.UUID] = ctx.values[source.id]
    return ids


def embedding_model_id(node: EmbedderNode, settings: Settings) -> str:
    return catalogue.canonical(node.config.model or settings.default_embedding_model)


def chunking_embedder(graph: PipelineGraph, node: ChunkerNode) -> EmbedderNode:
    """The embedder a semantic chunker splits with: the first one it feeds."""
    return next(c for c in children_of(graph, node.id) if isinstance(c, EmbedderNode))


async def index_fingerprint(
    session: AsyncSession, project_id: uuid.UUID, document_ids: Sequence[uuid.UUID]
) -> str:
    """md5 of the ordered chunk ids of these documents: it changes when any is re-chunked."""
    row = await session.execute(
        text(
            "SELECT md5(coalesce(string_agg(id::text, ',' ORDER BY id), '')) FROM chunks "
            "WHERE project_id = :p AND document_id = ANY(CAST(:docs AS uuid[]))"
        ),
        {"p": project_id, "docs": list(document_ids)},
    )
    return str(row.scalar_one())


def _token_cost(chars: int, embedder: Embedder) -> float:
    """The estimate `run_query` makes for the query: embedders report no usage."""
    return chars / CHARS_PER_TOKEN * embedder.price_per_million_tokens / 1e6


def _optional_llm(settings: Settings) -> LLM | None:
    """For rerankers, most of which need none: the one that does reports it missing itself."""
    try:
        return get_llm(settings)
    except ProviderUnavailable:
        return None


def preview(value: str) -> str:
    cut = sanitize_text(value)
    return cut if len(cut) <= PREVIEW_CHARS else cut[:PREVIEW_CHARS] + "..."


def _results(value: Retrieved) -> list[dict[str, Any]]:
    return [
        {
            "chunk_id": str(c.chunk_id),
            "document_id": str(c.document_id),
            "filename": sanitize_text(value.filenames.get(c.document_id, "")),
            "score": c.score,
            "rank": rank,
            "preview": preview(c.text),
        }
        for rank, c in enumerate(value.chunks, start=1)
    ]


# -- the node types -------------------------------------------------------------------------------


async def _source(node: SourceNode, ctx: RunContext, job: JobContext) -> NodeResult:
    async with job.sessionmaker() as session:
        await _project(session, ctx)
        rows = (
            await session.execute(
                select(Document.id, func.char_length(func.coalesce(Document.extracted_text, "")))
                .where(
                    Document.project_id == ctx.project_id,
                    Document.owner_id == ctx.owner_id,
                    Document.status == "ready",
                )
                .order_by(Document.original_filename, Document.id)
            )
        ).all()
    chars = {row[0]: row[1] for row in rows}
    if node.config.mode == "documents":
        wanted = list(dict.fromkeys(node.config.document_ids))
        missing = sum(i not in chars for i in wanted)
        if missing:
            raise _fail(
                "document_not_ready",
                f"{missing} of the {len(wanted)} listed documents are not ready in this project",
            )
        chars = {i: chars[i] for i in wanted}
    if not chars:
        raise _fail("no_ready_documents", "The project has no ready documents")
    ids = list(chars)
    return NodeResult(
        output={"documents": len(ids), "total_chars": sum(chars.values())},
        value=ids,
        checkpoint={"value": [str(i) for i in ids]},
    )


async def _store_chunking(job: JobContext, ctx: RunContext, config: dict[str, Any]) -> None:
    """Remember on the project how it is now chunked, as a chunk run does. Its embedding model
    changes later, once every chunk has a vector of the new one (`_embedder`)."""
    async with job.sessionmaker() as session:
        if not await queue.lock_lease(session, job.job_id, job.lease):
            raise JobCancelledError(str(job.job_id))
        project = (
            await session.execute(
                select(Project)
                .where(Project.id == ctx.project_id, Project.owner_id == ctx.owner_id)
                .with_for_update(key_share=True)
            )
        ).scalar_one_or_none()
        if project is None:
            raise _fail("project_missing", "The project of this run no longer exists")
        project.corpus_config = {**project.corpus_config, "chunking": config}
        await session.commit()


async def _missing_chars(
    job: JobContext, ctx: RunContext, ids: list[uuid.UUID], model_id: str
) -> int:
    """The characters of these documents' chunks that have no vector of the model yet."""
    async with job.sessionmaker() as session:
        total = await session.execute(
            text(
                "SELECT coalesce(sum(char_length(coalesce(c.embed_text, c.text))), 0) "
                "FROM chunks c WHERE c.project_id = :p "
                "AND c.document_id = ANY(CAST(:docs AS uuid[])) AND NOT EXISTS "
                "(SELECT 1 FROM chunk_embeddings e "
                "WHERE e.chunk_id = c.id AND e.model_id = :m)"
            ),
            {"p": ctx.project_id, "docs": ids, "m": model_id},
        )
        return int(total.scalar_one())


async def _embed(
    job: JobContext, ctx: RunContext, ids: list[uuid.UUID], embedder: Embedder
) -> tuple[embedding_service.EmbedReport, int]:
    """Give these documents' chunks their missing vectors; with the report, the characters that
    were missing one."""
    # Two nodes embedding with one model would both find the same chunks missing and both pay.
    async with ctx.locks.setdefault(f"embed:{embedder.model_id}", asyncio.Lock()):
        chars = await _missing_chars(job, ctx, ids, embedder.model_id)
        report = await embedding_service.embed_missing(
            job.sessionmaker,
            ctx.project_id,
            embedder,
            check_cancel=job.raise_if_cancelled,
            document_ids=ids,
        )
    return report, chars


async def _project_embedder(job: JobContext, ctx: RunContext, own_model: str) -> Embedder | None:
    """The embedder of the project's model, when it is not the run's."""
    async with job.sessionmaker() as session:
        project = await session.get(Project, ctx.project_id)
    if project is None or project.owner_id != ctx.owner_id:
        raise _fail("project_missing", "The project of this run no longer exists")
    model_id = chunking_service.resolve_embedding_model(project, None, job.settings)
    return None if model_id == own_model else get_embedder(model_id, job.settings)


async def _chunker(node: ChunkerNode, ctx: RunContext, job: JobContext) -> NodeResult:
    ids: list[uuid.UUID] = ctx.parent_value(node.id)
    config = node.config.to_chunk_config()
    model_id = embedding_model_id(chunking_embedder(ctx.graph, node), job.settings)
    embedder = get_embedder(model_id, job.settings)
    spec = get_spec(config.method)
    llm = get_llm(job.settings) if spec.needs_llm else None
    source = next(n for n in ctx.graph.nodes if isinstance(n, SourceNode))
    also: Embedder | None = None
    if source.config.mode == "project":
        await _store_chunking(job, ctx, config.model_dump(mode="json"))
    else:  # before any chunk is replaced: an unusable model fails the node with the index intact
        also = await _project_embedder(job, ctx, embedder.model_id)

    report = await chunking_service.ensure_chunks(
        job, ctx.project_id, config, embedder, llm, document_ids=ids
    )
    failed = sum(f["status"] in FAILED_FILE_STATUSES for f in report.files)
    if failed:
        raise _fail("chunking_failed", f"{failed} of {len(ids)} documents could not be chunked")
    chunks = sum(f["chunks"] for f in report.files)
    if not chunks:
        raise _fail("no_chunks", f"The {len(ids)} documents gave no chunk")
    done = [
        uuid.UUID(f["document_id"])
        for f in report.files
        if f["status"] == chunking_service.STATUS_DONE
    ]

    async with job.sessionmaker() as session:
        fingerprint = await index_fingerprint(session, ctx.project_id, ids)
        rechunked_chars = 0
        if done:
            length = func.char_length(func.coalesce(Document.extracted_text, ""))
            total = select(func.coalesce(func.sum(length), 0)).where(Document.id.in_(done))
            rechunked_chars = (await session.execute(total)).scalar_one()

    cost: float | None = 0.0
    provider: str | None = None
    model: str | None = None
    base = get_spec(config.base_method) if config.method == "contextual" else None
    if spec.needs_embedder or (base is not None and base.needs_embedder):
        provider, model = embedder.provider, embedder.model_id
        cost = _token_cost(int(rechunked_chars), embedder)
    if report.contextual is not None and llm is not None:
        provider, model = llm.provider, report.contextual.get("model") or llm.default_model
        spent = report.contextual.get("cost_usd")
        # a call that failed returned no usage and may still have been billed
        if report.context_failures and is_paid(llm.provider):
            spent = None
        cost = None if spent is None or cost is None else cost + float(spent)

    # Re-chunking removed the vectors of the project's model: without them the listed documents
    # would drop out of the project's search.
    project_model: dict[str, Any] | None = None
    if also is not None:
        embedded, chars = await _embed(job, ctx, ids, also)
        if embedded.failed:
            message = f"{embedded.failed} chunks have no vector of the project's model"
            raise _fail("embedding_incomplete", message)
        project_model = {"model": also.model_id, "embedded_now": embedded.embedded}
        if embedded.embedded:
            spent = _token_cost(chars, also)
            cost = None if cost is None else cost + spent
            provider, model = provider or also.provider, model or also.model_id

    notes = []
    if report.context_failures:
        notes.append(
            f"{report.context_failures} chunks have no model-written context; "
            "the next run tries them again"
        )
    return NodeResult(
        output={
            "method": config.method,
            "chunk_size": config.chunk_size,
            "overlap": config.overlap,
            "documents": len(report.files),
            "chunks": chunks,
            "rechunked": len(done),
            "unchanged": len(report.files) - len(done),
            "status": "partial" if notes else "ok",
            "context_failures": report.context_failures,
            "notes": notes,
            # set in `documents` mode when the project searches with another model
            "project_model": project_model,
        },
        value=fingerprint,
        checkpoint={"value": fingerprint},
        provider=provider,
        model=model,
        cost_usd=cost,
    )


async def _embedder(node: EmbedderNode, ctx: RunContext, job: JobContext) -> NodeResult:
    ids = _document_ids(ctx)
    model_id = embedding_model_id(node, job.settings)
    embedder = get_embedder(model_id, job.settings)
    report, missing_chars = await _embed(job, ctx, ids, embedder)
    async with job.sessionmaker() as session:
        chunks = await embedding_service.count_chunks(session, ctx.project_id, document_ids=ids)
        embedded = await embedding_service.count_embedded(
            session, ctx.project_id, embedder.model_id, document_ids=ids
        )
    if not chunks:
        raise _fail("no_chunks", "The documents have no chunks left")
    if embedded < chunks:
        raise _fail(
            "embedding_incomplete", f"{chunks - embedded} of {chunks} chunks have no vector"
        )
    truncated = await embedding_service.count_truncated(
        job.sessionmaker, ctx.project_id, embedder, document_ids=ids
    )
    notes = []
    if truncated:
        notes.append(f"{truncated} chunks are longer than {embedder.model_id} reads")
    elif truncated is None:
        notes.append("the chunks longer than the model reads could not be counted")
    source = next(n for n in ctx.graph.nodes if isinstance(n, SourceNode))
    chunker = next(n for n in ctx.graph.nodes if isinstance(n, ChunkerNode))
    if source.config.mode == "project" and chunking_embedder(ctx.graph, chunker).id == node.id:
        left = await chunking_service.adopt_embedding_model(job, ctx.project_id, embedder.model_id)
        if left:
            notes.append(
                f"the project keeps its earlier embedding model: {left} of its chunks have no "
                f"vector of {embedder.model_id}"
            )
    return NodeResult(
        output={
            "model": embedder.model_id,
            "provider": embedder.provider,
            "dim": embedder.dim,
            "chunks": chunks,
            "embedded_now": report.embedded,
            # chunks longer than the model reads; null: they could not be counted
            "truncated_chunks": truncated,
            "status": "partial" if notes else "ok",
            "notes": notes,
        },
        value=embedder.model_id,
        checkpoint={"value": embedder.model_id},
        provider=embedder.provider,
        model=embedder.model_id,
        cost_usd=_token_cost(missing_chars, embedder),
    )


async def _vector_store(node: VectorStoreNode, ctx: RunContext, job: JobContext) -> NodeResult:
    model_id: str = ctx.parent_value(node.id)
    embedder = get_embedder(model_id, job.settings)
    async with job.sessionmaker() as session:
        chunks = await embedding_service.count_chunks(
            session, ctx.project_id, document_ids=_document_ids(ctx)
        )
    return NodeResult(
        output={
            "provider": node.config.provider,
            "distance": node.config.distance,
            "model": model_id,
            "dim": embedder.dim,
            "chunks": chunks,
            # An index exists for this dimension. A search uses it only above this many
            # candidate chunks (filters count); below that it is exact.
            "ann_index": embedding_service.uses_ann_index(embedder.dim),
            "exact_scan_max_chunks": EXACT_SCAN_MAX_ROWS,
        },
        value=model_id,
        checkpoint={"value": model_id},
    )


def retriever_params(
    graph: PipelineGraph,
    node: RetrieverNode,
    query: str,
    embedding_model: str,
    document_ids: Sequence[uuid.UUID],
) -> QueryParams:
    """The retrieval (no rerank) this node runs, over the documents of the source node."""
    c = node.config
    f = c.filters
    filters = RetrievalFilters(
        document_ids=tuple(document_ids),
        file_type=f.file_type if f else None,
        metadata=f.metadata if f else None,
        date_after=f.date_after if f else None,
        date_before=f.date_before if f else None,
        min_chunk_size=f.min_chunk_size if f else None,
    )
    return QueryParams(
        query=query,
        method=c.primary,
        top_k=retrieval_depth(graph, node),
        alpha=c.alpha,
        mmr_lambda=c.mmr_lambda,
        fetch_k=c.fetch_k,
        augmentation=c.augmentation,
        variants=c.variants,
        filters=filters,
        embedding_model=embedding_model,
        children=tuple(c.children) if c.children else None,
        window=c.window,
        parent_size=c.parent_size,
        rrf_k=c.rrf_k,
    )


def _query(ctx: RunContext) -> str:
    if ctx.query is None:
        raise _fail("query_required", "This node needs a query")
    return ctx.query


async def _retriever(node: RetrieverNode, ctx: RunContext, job: JobContext) -> NodeResult:
    params = retriever_params(
        ctx.graph, node, _query(ctx), ctx.parent_value(node.id), _document_ids(ctx)
    )
    _, augmentation_kind, _ = query_service.plan_method(params.method, params.augmentation)
    llm = get_llm(job.settings) if augmentation_kind is not None else None
    async with job.sessionmaker() as session:
        project = await _project(session, ctx)
        outcome = await query_service.run_query(session, job.settings, project, params, llm=llm)
    result, augmentation = outcome.result, outcome.augmentation
    status: str = result.status
    notes = list(result.notes)
    if augmentation is not None and augmentation.status == "failed":
        status = "degraded"
        notes.append(f"augmentation failed: {augmentation.error}")
    value = Retrieved(
        chunks=result.chunks,
        filenames=outcome.filenames,
        embedding_model=outcome.embedding_model,
        augmentation=augmentation.kind if augmentation is not None else None,
    )
    return NodeResult(
        output={
            "method": outcome.method,
            "status": status,
            "notes": [sanitize_text(n) for n in notes],
            "embedding_model": value.embedding_model,
            "augmentation": value.augmentation,
            "results": _results(value),
        },
        value=value,
        checkpoint=_retrieved_checkpoint(value),
        provider=outcome.embedding_provider,
        model=outcome.embedding_model,
        cost_usd=outcome.trace.cost_usd,
    )


async def _reranker(node: RerankerNode, ctx: RunContext, job: JobContext) -> NodeResult:
    before: Retrieved = ctx.parent_value(node.id)
    c = node.config
    if c.primary.startswith("llm_"):
        check_llm_model(job.settings, c.model)
    context = rerank_registry.BuildContext(settings=job.settings, llm=_optional_llm(job.settings))
    reranker = rerank_registry.build(c.primary, c.model, c.parameters, context)
    result = await reranker.rerank(_query(ctx), before.chunks[: c.top_n], c.top_k)
    value = Retrieved(
        chunks=result.items,
        filenames=before.filenames,
        embedding_model=before.embedding_model,
        augmentation=before.augmentation,
    )
    notes = list(result.notes)
    if result.status != "ok" and result.error:
        notes.append(result.error)
    return NodeResult(
        output={
            "method": rerank_registry.get_info(c.primary).name,
            "implementation": result.implementation,
            "score_kind": result.score_kind,
            "status": result.status,
            "notes": [sanitize_text(n) for n in notes],
            "embedding_model": value.embedding_model,
            "augmentation": value.augmentation,
            "results": _results(value),
        },
        value=value,
        checkpoint=_retrieved_checkpoint(value),
        provider=result.provider,
        model=result.model,
        cost_usd=result.usage.cost_usd,
    )


def _answer_output(answer: AnswerResult, filenames: dict[uuid.UUID, str]) -> dict[str, Any]:
    """The fields of `schemas.pipeline_test.AnswerOut`, as JSON."""
    return {
        "status": answer.status,
        "text": sanitize_text(answer.text),
        "citations": [
            {
                "index": c.index,
                "chunk_id": str(c.chunk_id),
                "document_id": str(c.document_id),
                "filename": sanitize_text(filenames.get(c.document_id, "")),
            }
            for c in answer.citations
        ],
        "invalid_citations": answer.invalid_citations,
        "context_count": answer.context_count,
        "provider": answer.provider,
        "model": answer.model,
        "error": answer.error,
        "notes": answer.notes,
        "prompt_tokens": answer.prompt_tokens,
        "completion_tokens": answer.completion_tokens,
        "cost_usd": answer.cost_usd,
        "latency_ms": answer.latency_ms,
    }


async def _generator(node: GeneratorNode, ctx: RunContext, job: JobContext) -> NodeResult:
    before: Retrieved = ctx.parent_value(node.id)
    c = node.config
    llm = get_llm(job.settings)
    answer = await generate_answer(
        llm,
        _query(ctx),
        before.chunks,
        model=c.model,
        temperature=c.temperature,
        max_tokens=c.max_tokens,
        context_chunks=c.context_chunks,
        max_chars=c.context_chars,
        instructions=c.system_prompt,
    )
    if answer.status == "failed":
        raise AppError(
            ErrorCode.EXTERNAL_SERVICE_ERROR,
            answer.error or "The answer could not be generated",
            details={"reason": "generation_failed"},
        )
    return NodeResult(
        output=_answer_output(answer, before.filenames),
        value=None,
        checkpoint={"value": None},
        provider=answer.provider,
        model=answer.model,
        cost_usd=answer.cost_usd,
    )


async def execute(node: Node, ctx: RunContext, job: JobContext) -> NodeResult:
    """Run one node. Its inputs are in `ctx.values`; raising marks the node failed."""
    if isinstance(node, SourceNode):
        return await _source(node, ctx, job)
    if isinstance(node, ChunkerNode):
        return await _chunker(node, ctx, job)
    if isinstance(node, EmbedderNode):
        return await _embedder(node, ctx, job)
    if isinstance(node, VectorStoreNode):
        return await _vector_store(node, ctx, job)
    if isinstance(node, RetrieverNode):
        return await _retriever(node, ctx, job)
    if isinstance(node, RerankerNode):
        return await _reranker(node, ctx, job)
    return await _generator(node, ctx, job)
