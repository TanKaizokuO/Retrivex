"""Run a rerank request: validate the documents, build the reranker, rank and map the result back.

The rerankers work on `RetrievedChunk`; request documents get synthetic ids so results map back by
input position (never by text, so duplicate texts are fine). Nothing here logs the query or text.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any

from retrivex.config import Settings
from retrivex.providers.llm.base import LLM
from retrivex.rerank import registry
from retrivex.rerank.base import RerankerInvalid, RerankResult
from retrivex.retrieval.base import RetrievedChunk
from retrivex.schemas.rerank import RerankDocument

_NAMESPACE = uuid.UUID("5d0a8c0e-2f4b-4d56-9a0f-6d3c1f0b7a11")


@dataclass
class RerankOutcome:
    method: str
    result: RerankResult
    positions: dict[uuid.UUID, int]  # chunk id -> index in the request
    latency_ms: float


def to_chunks(documents: list[RerankDocument]) -> list[RetrievedChunk]:
    """Chunks for the candidates; a missing or blank text is a 400 naming the document positions."""
    missing = [i for i, d in enumerate(documents) if d.text is None or not d.text.strip()]
    if missing:
        raise RerankerInvalid(
            "document_text_missing",
            "Every document needs a non-empty 'text'",
            indexes=missing[:20],
        )
    chunks: list[RetrievedChunk] = []
    for i, doc in enumerate(documents):
        cid = uuid.uuid5(_NAMESPACE, str(i))
        text = doc.text or ""
        chunks.append(
            RetrievedChunk(
                chunk_id=cid,
                document_id=cid,
                text=text,
                start_char=0,
                end_char=len(text),
                metadata=dict(doc.metadata) if doc.metadata else {},
                score=0.0,
                rank=i + 1,
            )
        )
    return chunks


async def run_rerank(
    settings: Settings,
    *,
    query: str,
    documents: list[RerankDocument],
    method: str,
    model: str | None,
    top_k: int,
    parameters: dict[str, Any],
    llm: LLM | None = None,
) -> RerankOutcome:
    chunks = to_chunks(documents)
    ctx = registry.BuildContext(settings=settings, llm=llm)
    reranker = registry.build(method, model, parameters, ctx)
    started = time.perf_counter()
    result = await reranker.rerank(query, chunks, top_k)
    return RerankOutcome(
        method=registry.get_info(method).name,
        result=result,
        positions={c.chunk_id: i for i, c in enumerate(chunks)},
        latency_ms=(time.perf_counter() - started) * 1000.0,
    )
