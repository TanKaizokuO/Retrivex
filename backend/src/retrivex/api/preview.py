"""Chunking preview (F-CHK-12): run a strategy on submitted text and return the chunks."""

import itertools
import logging
from typing import Any

import anyio
from fastapi import APIRouter, Depends, Request

from retrivex.auth.deps import CurrentUser, current_user
from retrivex.chunking import Chunk, ChunkingContext, chunk_text, get_spec
from retrivex.chunking.bridges import build_context
from retrivex.config import Settings
from retrivex.providers.embeddings.base import get_embedder
from retrivex.providers.llm.base import get_llm
from retrivex.ratelimit import charge_estimate, check_model_call_limit
from retrivex.schemas.preview import (
    ChunkingPreviewRequest,
    ChunkingPreviewResponse,
    PreviewChunk,
    PreviewMetrics,
)
from retrivex.services import call_estimates

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/preview", tags=["preview"], dependencies=[Depends(current_user)])


def _metrics(text: str, chunks: list[Chunk]) -> PreviewMetrics:
    if not chunks:
        return PreviewMetrics(count=0, avg_size=0.0, min=0, max=0, coverage=0.0)
    sizes = [len(c.text) for c in chunks]
    prefix = [0, *itertools.accumulate(0 if ch.isspace() else 1 for ch in text)]
    total = prefix[-1]
    covered = 0
    reach = 0  # the union of the (ascending) spans, counted once
    for c in chunks:
        lo = max(c.start_char, reach)
        if c.end_char > lo:
            covered += prefix[c.end_char] - prefix[lo]
            reach = c.end_char
    return PreviewMetrics(
        count=len(chunks),
        avg_size=round(sum(sizes) / len(sizes), 2),
        min=min(sizes),
        max=max(sizes),
        coverage=round(covered / total, 4) if total else 1.0,
    )


@router.post("/chunking", response_model=ChunkingPreviewResponse)
async def preview_chunking(
    body: ChunkingPreviewRequest, request: Request, user: CurrentUser
) -> ChunkingPreviewResponse:
    """The chunks a project run would produce (same code path), without storing anything.

    Invalid configs are 422 (overlap over half the size, out-of-range numbers) or 400 (unknown or
    unavailable method). Strategies that call a model (semantic embeddings, contextual LLM) count
    against the per-user model-call limits, each call as it is made, retries included; a request
    known to need more than the minute allows (retries not counted) is 400 before any call, and
    one that only turns out to is stopped there. Offline defaults (`retrivex-hash-384`, `fake`) are
    labelled in the response and in each chunk.
    """
    settings: Settings = request.app.state.settings
    config = body.config
    spec = get_spec(config.method)
    base = get_spec(config.base_method) if config.method == "contextual" else None
    needs_embedder = spec.needs_embedder or (base is not None and base.needs_embedder)
    if spec.needs_llm or needs_embedder:
        check_model_call_limit(request, user)
        calls = await anyio.to_thread.run_sync(
            call_estimates.preview_calls, settings, body.text, config
        )
        await charge_estimate(request, user, calls)

    context: ChunkingContext
    embedding_model: str | None = None
    if spec.needs_llm or needs_embedder:
        embedder = (
            get_embedder(settings.default_embedding_model, settings) if needs_embedder else None
        )
        llm = get_llm(settings) if spec.needs_llm else None
        context = build_context(
            embedder=embedder,
            llm=llm,
            title=body.title,
            max_doc_chars=settings.contextual_max_doc_chars,
        )
        embedding_model = embedder.model_id if embedder is not None else None
    else:
        context = ChunkingContext(title=body.title)

    chunks = await anyio.to_thread.run_sync(chunk_text, body.text, config, context)
    stats: dict[str, Any] | None = context.stats.get("contextual")
    logger.info(
        "chunking preview",
        extra={"method": config.method, "chars": len(body.text), "chunk_count": len(chunks)},
    )
    return ChunkingPreviewResponse(
        chunks=[
            PreviewChunk(
                id=f"preview_{i}",
                text=c.text,
                start=c.start_char,
                end=c.end_char,
                metadata=c.metadata,
            )
            for i, c in enumerate(chunks)
        ],
        metrics=_metrics(body.text, chunks),
        method=config.method,
        embedding_model=embedding_model
        or (
            chunks[0].metadata.get("embedding_model")
            if chunks and config.method == "semantic"
            else None
        ),
        context=stats,
    )
