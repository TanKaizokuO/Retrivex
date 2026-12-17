"""Adapters from the async providers to the synchronous callables chunking strategies take.

Chunking is CPU-bound pure logic that runs in a worker thread (`anyio.to_thread.run_sync`); these
bridges call back into the event loop with `anyio.from_thread.run`, so they only work from such a
thread.
"""

from collections.abc import Sequence

from anyio import from_thread

from retrivex.chunking.base import (
    ChunkingContext,
    ContextFn,
    ContextOutcome,
    ContextRequest,
    EmbedFn,
)
from retrivex.providers.embeddings.base import Embedder
from retrivex.providers.llm.base import LLM, LLMTask
from retrivex.providers.llm.prompts import build_contextualize_messages

CONTEXT_MAX_TOKENS = 100


def sync_embedder(embedder: Embedder) -> EmbedFn:
    def embed(texts: Sequence[str]) -> list[list[float]]:
        return from_thread.run(embedder.embed_documents, list(texts))

    return embed


def sync_context_writer(llm: LLM, model: str | None = None) -> ContextFn:
    """A per-chunk context writer calling task `contextualize_chunk` on ``llm``."""

    def write(request: ContextRequest) -> ContextOutcome:
        messages = build_contextualize_messages(
            title=request.title,
            section=request.section,
            lead=request.lead,
            document=request.document,
            chunk=request.chunk,
        )

        async def call() -> ContextOutcome:
            result = await llm.complete(
                messages,
                task=LLMTask.CONTEXTUALIZE_CHUNK,
                model=model,
                max_tokens=CONTEXT_MAX_TOKENS,
            )
            return ContextOutcome(
                text=result.text,
                provider=result.provider,
                model=result.model,
                cost_usd=result.cost_usd,
                prompt_tokens=result.usage.prompt_tokens,
                completion_tokens=result.usage.completion_tokens,
            )

        return from_thread.run(call)

    return write


def build_context(
    *,
    embedder: Embedder | None = None,
    llm: LLM | None = None,
    llm_model: str | None = None,
    title: str | None = None,
    max_doc_chars: int | None = None,
) -> ChunkingContext:
    """A `ChunkingContext` wired to async providers (call chunking via `anyio.to_thread`)."""
    context = ChunkingContext(title=title)
    if embedder is not None:
        context.embedder = sync_embedder(embedder)
        context.embedder_name = embedder.model_id
    if llm is not None:
        context.llm = sync_context_writer(llm, llm_model)
        context.llm_model = llm_model or llm.default_model
    if max_doc_chars is not None:
        context.max_doc_chars = max_doc_chars
    return context
