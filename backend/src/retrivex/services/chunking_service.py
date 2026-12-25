"""Project chunking run (F-CHK-02): the `project.chunk` job and its request-side helpers.

Per document: skip when the stored chunks already carry the same `config_hash` (and not `force`),
otherwise replace them with one bulk insert, then embed whatever is missing for the project's
embedding model (`services.embedding_service`). Per-file statuses, the embedding report and the
contextual statistics go to the job result. A document with chunks whose model context failed is
stored under another hash, so the next run does it again, and the run is `partial`.

Overlapping runs cannot duplicate chunks: queueing locks the project row, and writing a document's
chunks locks the job's lease and the document row and rechecks the text that was chunked.

Strategies that call no model go through `compute` (a capped child process for a large text).
Those that call one run in a worker thread and reach the async providers through `chunking.bridges`.
"""

import hashlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import anyio
from anyio import from_thread
from pydantic import ValidationError
from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.chunking import (
    Chunk as ChunkResult,
)
from retrivex.chunking import (
    ChunkConfig,
    ChunkingError,
    chunk_text,
    get_spec,
)
from retrivex.chunking.base import ContextCacheKey, ContextOutcome
from retrivex.chunking.bridges import build_context
from retrivex.compute import ChunkingLimitError, chunk_plain
from retrivex.config import Settings
from retrivex.db.models.chunk import Chunk
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
from retrivex.jobs import queue
from retrivex.jobs.worker import JobCancelledError, JobContext, register
from retrivex.providers.allowlist import check_embedding_model
from retrivex.providers.embeddings import catalogue
from retrivex.providers.embeddings.base import Embedder, get_embedder
from retrivex.providers.llm.base import LLM, get_llm
from retrivex.services import embedding_service, index_guard, project_stats

logger = logging.getLogger(__name__)

JOB_KIND = "project.chunk"
INSERT_BATCH = 500  # rows per INSERT statement (15 columns, well under the bind-parameter limit)
EMBED_PROGRESS_START = 80  # the chunking phase fills 0..80, embedding 80..99

STATUS_DONE = "done"
STATUS_SKIPPED = "skipped"
STATUS_EXTRACTION_FAILED = "extraction_failed"
STATUS_CHUNKING_FAILED = "chunking_failed"
CHANGED_MESSAGE = "The document changed while it was being chunked; run chunking again"


# -- pure helpers ---------------------------------------------------------------------------------


def config_hash(config: ChunkConfig, text: str, context_key: str | None = None) -> str:
    """Fingerprint of everything that determines a document's chunks.

    The chunking config, the extracted text and, for strategies that use a model, which model
    (`context_key`), so changing any of them re-chunks and an identical re-run is skipped.
    """
    text_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return config_hash_of(config, text_digest, context_key)


def config_hash_of(config: ChunkConfig, text_digest: str, context_key: str | None = None) -> str:
    """`config_hash` from the sha256 of the text's UTF-8, which the database can compute."""
    payload = json.dumps(
        {
            "config": config.model_dump(mode="json"),
            "text": text_digest,
            "context": context_key,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def chunk_rows(
    document: Document,
    chunks: list[ChunkResult],
    config: ChunkConfig,
    digest: str,
) -> list[dict[str, Any]]:
    """Insert rows for `chunks`. `metadata.embed_text` moves to the `embed_text` column."""
    rows: list[dict[str, Any]] = []
    for chunk in chunks:
        metadata = dict(chunk.metadata)
        embed_text = metadata.pop("embed_text", None)
        rows.append(
            {
                "id": uuid.uuid4(),
                "document_id": document.id,
                "project_id": document.project_id,
                "chunk_index": chunk.index,
                "text": chunk.text,
                "embed_text": embed_text,
                "start_char": chunk.start_char,
                "end_char": chunk.end_char,
                "chunking_method": config.method,
                "chunk_size": config.chunk_size,
                "chunk_overlap": config.overlap,
                "config_hash": digest,
                "chunk_metadata": metadata,
                "token_count": len(chunk.text.split()),
            }
        )
    return rows


def merge_contextual(total: dict[str, Any] | None, stats: dict[str, Any]) -> dict[str, Any]:
    """Add one document's contextual stats to the run total (cost is None once any is unknown)."""
    if total is None:
        return dict(stats)
    merged = dict(total)
    for key in ("llm_calls", "cache_hits", "failures", "deterministic", "prompt_tokens"):
        merged[key] = merged.get(key, 0) + stats.get(key, 0)
    merged["completion_tokens"] = merged.get("completion_tokens", 0) + stats.get(
        "completion_tokens", 0
    )
    cost, add = merged.get("cost_usd"), stats.get("cost_usd")
    merged["cost_usd"] = None if cost is None or add is None else cost + add
    for key in ("provider", "model"):
        if stats.get(key) is not None:
            merged[key] = stats[key]
    return merged


def context_key(config: ChunkConfig, embedder: Embedder, llm: LLM | None) -> str | None:
    """The model identity that shapes a document's chunks (semantic embedder, contextual LLM)."""
    return model_context_key(config, embedder.model_id, llm)


def model_context_key(config: ChunkConfig, embedding_model: str, llm: LLM | None) -> str | None:
    """`context_key` for a caller that has no embedder built."""
    spec = get_spec(config.method)
    base = get_spec(config.base_method) if config.method == "contextual" else None
    parts: list[str] = []
    if spec.needs_embedder or (base is not None and base.needs_embedder):
        parts.append(f"embedder={embedding_model}")
    if spec.needs_llm and llm is not None:
        parts.append(f"llm={llm.provider}:{llm.default_model}")
    return ";".join(parts) or None


async def delete_document_chunks(session: AsyncSession, document_id: uuid.UUID) -> int:
    """Remove a document's chunks (their embeddings cascade). Used when it is reprocessed."""
    result = await session.execute(delete(Chunk).where(Chunk.document_id == document_id))
    return int(getattr(result, "rowcount", 0) or 0)


def incomplete_hash(digest: str) -> str:
    """The hash stored for chunks whose contexts partly failed: it equals no `config_hash`, so a
    later run never skips them."""
    return hashlib.sha256(f"incomplete:{digest}".encode()).hexdigest()


# -- request side ---------------------------------------------------------------------------------


def resolve_config(project: Project, requested: ChunkConfig | None) -> ChunkConfig:
    """The request's config, else the one stored on the project, else the defaults."""
    if requested is not None:
        return requested
    stored = project.corpus_config.get("chunking")
    return stored_config(stored) if stored else ChunkConfig()


def stored_config(data: object) -> ChunkConfig:
    """A config read back from the database. One saved under older rules is reported as a
    validation error rather than a 500."""
    try:
        return ChunkConfig.model_validate(data)
    except ValidationError as exc:
        reasons = "; ".join(
            ": ".join([*map(str, e["loc"]), e["msg"].removeprefix("Value error, ")])
            for e in exc.errors()
        )
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"The stored chunking settings are not valid ({reasons}). "
            "Send a new config to replace them.",
        ) from exc


def resolve_embedding_model(project: Project, requested: str | None, settings: Settings) -> str:
    """The catalogue id (an alias resolved: vectors are stored and counted under the id)."""
    return catalogue.canonical(
        requested
        or project.corpus_config.get("embedding_model")
        or settings.default_embedding_model
    )


async def enqueue_chunk_run(
    session: AsyncSession,
    settings: Settings,
    user: User,
    project: Project,
    *,
    config: ChunkConfig | None,
    embedding_model: str | None,
    force: bool,
) -> uuid.UUID:
    """Validate, remember the chunking config on the project and queue `project.chunk`; the
    job stores the embedding model once every chunk has a vector of it.

    The project row stays locked until the commit, so two requests cannot both pass the check for
    an active job.

    400 for a project without documents or an unknown/unavailable method, 409 while a chunk job
    or a pipeline run for the project is already queued or running (`index_guard`),
    `ProviderUnavailable` (503) for an embedding model that cannot be used. Commits.
    """
    await session.refresh(project, with_for_update={"key_share": True})
    count = (
        await session.execute(
            select(func.count()).select_from(Document).where(Document.project_id == project.id)
        )
    ).scalar_one()
    if count == 0:
        raise AppError(ErrorCode.BAD_REQUEST, "The project has no documents to chunk")
    resolved = resolve_config(project, config)
    get_spec(resolved.method)  # unknown method -> 400
    if resolved.method == "contextual":
        get_spec(resolved.base_method)
    model_id = resolve_embedding_model(project, embedding_model, settings)
    check_embedding_model(settings, model_id)
    get_embedder(model_id, settings)  # unknown / unavailable model -> typed error before queueing
    await index_guard.require_idle_index(session, project.id)
    project.corpus_config = {
        **project.corpus_config,
        "chunking": resolved.model_dump(mode="json"),
    }
    job = await queue.enqueue(
        session,
        owner_id=user.id,
        kind=JOB_KIND,
        payload={
            "project_id": str(project.id),
            "config": resolved.model_dump(mode="json"),
            "embedding_model": model_id,
            "force": force,
        },
        commit=False,
    )
    await session.commit()
    return job.id


# -- the job ---------------------------------------------------------------------------------------


async def adopt_embedding_model(ctx: JobContext, project_id: uuid.UUID, model_id: str) -> int:
    """Make `model_id` the project's embedding model once every chunk of the project has a vector
    of it: `/query` searches with the project's model, so an earlier switch would leave it with
    nothing to find. Returns how many chunks have none; when there are any, nothing is stored."""
    async with ctx.sessionmaker() as session:
        if not await queue.lock_lease(session, ctx.job_id, ctx.lease):
            raise JobCancelledError(str(ctx.job_id))
        project = await session.get(Project, project_id, with_for_update={"key_share": True})
        if project is None:
            return 0
        missing = await embedding_service.count_missing(session, project_id, model_id)
        if not missing:
            project.corpus_config = {**project.corpus_config, "embedding_model": model_id}
            await session.commit()
    return missing


async def _chunk_document(
    ctx: JobContext,
    document: Document,
    config: ChunkConfig,
    embedder: Embedder,
    llm: LLM | None,
    cache: dict[ContextCacheKey, ContextOutcome],
    digest: str,
) -> tuple[list[ChunkResult], dict[str, Any] | None]:
    """The document's chunks and the contextual stats. A strategy that calls no model goes through
    `compute` (a killable child for a large text); one that does runs in a worker thread with a
    deadline between its model calls."""
    spec = get_spec(config.method)
    base = get_spec(config.base_method) if config.method == "contextual" else None
    needs_embedder = spec.needs_embedder or (base is not None and base.needs_embedder)
    title = document.doc_metadata.get("title") or document.original_filename
    metadata = {**document.doc_metadata, "file_type": document.file_type}
    text = document.extracted_text or ""
    if not (spec.needs_llm or needs_embedder):
        work = chunk_plain(ctx.settings, text, config, title=title, metadata=metadata)
        return await ctx.abort_on_cancel(work), None

    context = build_context(
        embedder=embedder if needs_embedder else None,
        llm=llm if spec.needs_llm else None,
        llm_model=llm.default_model if spec.needs_llm and llm is not None else None,
        title=title,
        max_doc_chars=ctx.settings.contextual_max_doc_chars,
    )
    context.metadata = metadata
    context.doc_sha = document.sha256 or digest
    context.cache = cache  # shared across the run: identical (doc, span, model) calls are reused
    seconds = ctx.settings.chunking_model_timeout_seconds
    deadline = time.monotonic() + seconds

    def check_cancel() -> None:
        if time.monotonic() > deadline:
            raise ChunkingLimitError(
                f"Chunking this document took longer than {seconds:g} seconds and was stopped"
            )
        from_thread.run(ctx.raise_if_cancelled)

    context.check_cancel = check_cancel
    chunks = await anyio.to_thread.run_sync(chunk_text, text, config, context)
    return chunks, context.stats.get("contextual")


async def _replace_chunks(ctx: JobContext, document: Document, rows: list[dict[str, Any]]) -> bool:
    """Swap the document's chunks for `rows` in one transaction.

    The job's lease and the document row stay locked until the commit, so a cancelled or requeued
    run writes nothing and two writers cannot both insert. False, and nothing written, when the
    document is gone or its text is no longer the one that was chunked (it was reprocessed).
    """
    async with ctx.sessionmaker() as session:
        if not await queue.lock_lease(session, ctx.job_id, ctx.lease):
            raise JobCancelledError(str(ctx.job_id))
        current = (
            await session.execute(
                select(Document.status, Document.extracted_text)
                .where(Document.id == document.id)
                .with_for_update(key_share=True)
            )
        ).first()
        if (
            current is None
            or current.status != "ready"
            or current.extracted_text != document.extracted_text
        ):
            return False
        await delete_document_chunks(session, document.id)
        for start in range(0, len(rows), INSERT_BATCH):
            await session.execute(insert(Chunk), rows[start : start + INSERT_BATCH])
        await session.commit()
    return True


@dataclass
class EnsureReport:
    """`files` has one entry per document: `{document_id, filename, chunks, status[, error,
    context_failures]}`; `contextual` adds up the contextual statistics (None when unused)."""

    files: list[dict[str, Any]]
    contextual: dict[str, Any] | None

    @property
    def context_failures(self) -> int:
        return sum(f.get("context_failures", 0) for f in self.files)


async def ensure_chunks(
    ctx: JobContext,
    project_id: uuid.UUID,
    config: ChunkConfig,
    embedder: Embedder,
    llm: LLM | None,
    *,
    document_ids: Sequence[uuid.UUID] | None = None,
    force: bool = False,
    on_progress: Callable[[int, int], Awaitable[None]] | None = None,
) -> EnsureReport:
    """Give each document of the project (or each of `document_ids`) the chunks of `config`.

    A document whose chunks already carry the same `config_hash` is left alone unless `force`.
    `embedder` and `llm` are used by the strategies that need a model; nothing is embedded for
    storage here. `on_progress(position, total)` is called before each document. Raises
    `JobCancelledError` once the job is cancelled or its lease lost.
    """
    model_key = context_key(config, embedder, llm)
    query = select(Document.id, Document.original_filename).where(Document.project_id == project_id)
    if document_ids is not None:
        query = query.where(Document.id.in_(document_ids))
    async with ctx.sessionmaker() as session:
        docs = (
            await session.execute(query.order_by(Document.original_filename, Document.id))
        ).all()
    files: list[dict[str, Any]] = []
    contextual: dict[str, Any] | None = None
    cache: dict[ContextCacheKey, ContextOutcome] = {}

    for position, (document_id, filename) in enumerate(docs):
        await ctx.raise_if_cancelled()
        if on_progress is not None:
            await on_progress(position, len(docs))
        async with ctx.sessionmaker() as session:
            document = await session.get(Document, document_id)
            if document is None:
                continue  # deleted while the job was queued
            session.expunge(document)
            existing = (
                await session.execute(
                    select(
                        func.count(),
                        func.count(func.distinct(Chunk.config_hash)),
                        func.min(Chunk.config_hash),
                    ).where(Chunk.document_id == document_id)
                )
            ).one()
        entry: dict[str, Any] = {"document_id": str(document_id), "filename": filename}
        if document.status != "ready" or not document.extracted_text:
            entry.update(
                chunks=0,
                status=STATUS_EXTRACTION_FAILED,
                error=document.error or "The document has no extracted text",
            )
            files.append(entry)
            continue
        digest = config_hash(config, document.extracted_text, model_key)
        stored_count, distinct_hashes, stored_hash = existing
        if not force and stored_count > 0 and distinct_hashes == 1 and stored_hash == digest:
            entry.update(chunks=stored_count, status=STATUS_SKIPPED)
            files.append(entry)
            continue
        try:
            chunks, stats = await _chunk_document(
                ctx, document, config, embedder, llm, cache, digest
            )
        except ChunkingError as exc:
            entry.update(chunks=0, status=STATUS_CHUNKING_FAILED, error=str(exc))
            files.append(entry)
            continue
        if stats is not None:
            contextual = merge_contextual(contextual, stats)
        failures = sum("context_error" in chunk.metadata for chunk in chunks)
        stored_digest = incomplete_hash(digest) if failures else digest
        rows = await anyio.to_thread.run_sync(chunk_rows, document, chunks, config, stored_digest)
        if not await _replace_chunks(ctx, document, rows):
            entry.update(chunks=0, status=STATUS_CHUNKING_FAILED, error=CHANGED_MESSAGE)
            files.append(entry)
            continue
        entry.update(chunks=len(chunks), status=STATUS_DONE)
        if failures:
            entry["context_failures"] = failures
        files.append(entry)

    async with ctx.sessionmaker() as session:
        await project_stats.recompute(session, project_id)
        await session.commit()
    return EnsureReport(files=files, contextual=contextual)


@register(JOB_KIND)
async def run_project_chunking(ctx: JobContext) -> dict[str, Any] | None:
    """Payload `{project_id, config, embedding_model, force}`.

    Result: `{project_id, config, embedding_model, provider, total_chunks, embedded_chunks,
    is_complete, truncated_chunks, status, files, embedding, contextual?}` where each file is
    `{document_id, filename, chunks, status[, error, context_failures]}`. `status` is `partial`
    when an embedding batch or a chunk context failed. `truncated_chunks` is how many of the
    project's chunks are longer than the embedding model reads, so their vector covers only the
    start (local models; 0 for the others, null when it could not be counted).
    """
    project_id = uuid.UUID(str(ctx.payload["project_id"]))
    config = stored_config(ctx.payload["config"])
    force = bool(ctx.payload.get("force", False))
    embedder = get_embedder(str(ctx.payload["embedding_model"]), ctx.settings)
    spec = get_spec(config.method)
    llm = get_llm(ctx.settings) if spec.needs_llm else None

    async def chunking_progress(position: int, total: int) -> None:
        await ctx.set_progress(
            int(EMBED_PROGRESS_START * position / max(total, 1)),
            f"Chunking {position + 1}/{total}",
        )

    chunked = await ensure_chunks(
        ctx, project_id, config, embedder, llm, force=force, on_progress=chunking_progress
    )
    await ctx.raise_if_cancelled()

    async def progress(done: int, total: int) -> None:
        span = 99 - EMBED_PROGRESS_START
        await ctx.set_progress(
            EMBED_PROGRESS_START + int(span * done / max(total, 1)), f"Embedded {done}/{total}"
        )

    report = await embedding_service.embed_missing(
        ctx.sessionmaker,
        project_id,
        embedder,
        check_cancel=ctx.raise_if_cancelled,
        on_progress=progress,
    )
    async with ctx.sessionmaker() as session:
        total_chunks = await embedding_service.count_chunks(session, project_id)
        embedded = await embedding_service.count_embedded(session, project_id, embedder.model_id)
    truncated = await embedding_service.count_truncated(ctx.sessionmaker, project_id, embedder)
    await adopt_embedding_model(ctx, project_id, embedder.model_id)
    status = "completed" if report.failed == 0 and chunked.context_failures == 0 else "partial"
    result: dict[str, Any] = {
        "project_id": str(project_id),
        "status": status,
        "config": config.model_dump(mode="json"),
        "embedding_model": embedder.model_id,
        "provider": embedder.provider,
        "total_chunks": total_chunks,
        "embedded_chunks": embedded,
        "is_complete": total_chunks > 0 and embedded == total_chunks,
        "truncated_chunks": truncated,
        "files": chunked.files,
        "embedding": report.as_dict(),
    }
    if chunked.contextual is not None:
        result["contextual"] = chunked.contextual
        if llm is not None:
            result["context_provider"] = llm.provider
    logger.info(
        "project chunked",
        extra={"project_id": str(project_id), "chunks": total_chunks, "embedded": embedded},
    )
    return result
