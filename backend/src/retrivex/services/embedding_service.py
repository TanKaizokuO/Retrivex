"""Embedding stored chunks and searching them (F-EMB-05, F-EMB-08, F-CHK-15).

Vectors are stored per model in `chunk_embeddings` with their dimension (D16). All vector SQL is
parameterised: the vector travels as text and is cast with the model's dimension, which is an int
validated against the catalogue (never user text). Searching is `retrieval.pg_backend`, which says
when the partial HNSW index of a dimension is used and when the scan is exact.
"""

import logging
import math
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.config import Settings
from retrivex.db.models.chunk import HNSW_MAX_DIMENSION
from retrivex.jobs.worker import SessionMaker
from retrivex.providers.embeddings.base import Embedder, TruncatingEmbedder, get_embedder
from retrivex.providers.errors import ProviderError
from retrivex.retrieval.base import RetrievalFilters
from retrivex.retrieval.pg_backend import PgSearchBackend

logger = logging.getLogger(__name__)

MAX_BATCH = 100  # spec F-EMB-05: batches of 100
BATCH_ATTEMPTS = 2  # one retry on top of the provider's own HTTP retries
MAX_REPORTED_FAILURES = 50  # failed batches listed in a job result; the counts are always exact


class VectorError(ValueError):
    """A vector that cannot be stored or searched (wrong length, NaN or infinity)."""


@dataclass
class BatchFailure:
    batch_index: int
    chunks: int
    error: str
    chunk_ids: list[str]


@dataclass
class EmbedReport:
    model_id: str
    provider: str
    dim: int
    embedded: int = 0
    failed: int = 0
    batches: int = 0
    failures: list[BatchFailure] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model_id,
            "provider": self.provider,
            "dim": self.dim,
            "embedded_now": self.embedded,
            "failed": self.failed,
            "batches": self.batches,
            "failures": [
                {
                    "batch_index": f.batch_index,
                    "chunks": f.chunks,
                    "error": f.error,
                    "chunk_ids": f.chunk_ids[:20],
                }
                for f in self.failures[:MAX_REPORTED_FAILURES]
            ],
        }


def vector_literal(vector: Sequence[float], dim: int) -> str:
    """pgvector text form of `vector`; raises `VectorError` unless it has `dim` finite values."""
    if len(vector) != dim:
        raise VectorError(f"Vector has {len(vector)} values; this model has {dim} dimensions")
    if not all(math.isfinite(v) for v in vector):
        raise VectorError("Vector values must be finite numbers")
    return "[" + ",".join(repr(float(v)) for v in vector) + "]"


def batch_size_for(embedder: Embedder) -> int:
    return max(1, min(embedder.batch_size, MAX_BATCH))


def _in_documents(document_ids: Sequence[uuid.UUID] | None, params: dict[str, Any]) -> str:
    """SQL limiting `chunks c` to these documents (none of them: no row); "" for None."""
    if document_ids is None:
        return ""
    params["docs"] = list(document_ids)
    return "AND c.document_id = ANY(CAST(:docs AS uuid[])) "


async def count_embedded(
    session: AsyncSession,
    project_id: uuid.UUID,
    model_id: str,
    *,
    document_ids: Sequence[uuid.UUID] | None = None,
) -> int:
    params: dict[str, Any] = {"p": project_id, "m": model_id}
    within = _in_documents(document_ids, params)
    row = await session.execute(
        text(
            f"SELECT count(*) FROM chunks c WHERE c.project_id = :p {within}AND EXISTS "
            "(SELECT 1 FROM chunk_embeddings e WHERE e.chunk_id = c.id AND e.model_id = :m)"
        ),
        params,
    )
    return int(row.scalar_one())


async def count_chunks(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    document_ids: Sequence[uuid.UUID] | None = None,
) -> int:
    params: dict[str, Any] = {"p": project_id}
    within = _in_documents(document_ids, params)
    row = await session.execute(
        text(f"SELECT count(*) FROM chunks c WHERE c.project_id = :p {within}"), params
    )
    return int(row.scalar_one())


async def store_embeddings(
    session: AsyncSession,
    embedder: Embedder,
    chunk_ids: Sequence[uuid.UUID],
    vectors: Sequence[Sequence[float]],
) -> None:
    """Insert one vector per chunk after checking count and dimension (nothing is written on error).

    Does not commit. Existing (chunk, model) rows are replaced.
    """
    if len(vectors) != len(chunk_ids):
        raise VectorError(f"Expected {len(chunk_ids)} vectors, got {len(vectors)}")
    rows = [
        {
            "c": chunk_id,
            "m": embedder.model_id,
            "d": embedder.dim,
            "p": embedder.provider,
            "v": vector_literal(vector, embedder.dim),
        }
        for chunk_id, vector in zip(chunk_ids, vectors, strict=True)
    ]
    if not rows:
        return
    await session.execute(
        text(
            "INSERT INTO chunk_embeddings (chunk_id, model_id, dim, provider, embedding) "
            "VALUES (:c, :m, :d, :p, CAST(:v AS vector)) "
            "ON CONFLICT (chunk_id, model_id) DO UPDATE SET dim = EXCLUDED.dim, "
            "provider = EXCLUDED.provider, embedding = EXCLUDED.embedding, created_at = now()"
        ),
        rows,
    )


async def _embed_with_retry(embedder: Embedder, texts: list[str]) -> list[list[float]]:
    last: ProviderError | None = None
    for _ in range(BATCH_ATTEMPTS):
        try:
            return await embedder.embed_documents(texts)
        except ProviderError as exc:
            last = exc
    assert last is not None
    raise last


async def embed_missing(
    sessionmaker: SessionMaker,
    project_id: uuid.UUID,
    embedder: Embedder,
    *,
    check_cancel: Callable[[], Any] | None = None,
    on_progress: Callable[[int, int], Any] | None = None,
    document_ids: Sequence[uuid.UUID] | None = None,
) -> EmbedReport:
    """Embed the project's chunks that have no vector for `embedder.model_id`, in batches.
    `document_ids` limits it to the chunks of those documents.

    A batch that still fails after a retry is recorded (with its chunk ids) in the report and its
    chunks stay unembedded; the other batches continue. `ProviderUnavailable` (no key, extra not
    installed) is not a batch failure and propagates. Embeds `embed_text` when present.
    """
    report = EmbedReport(embedder.model_id, embedder.provider, embedder.dim)
    size = batch_size_for(embedder)
    async with sessionmaker() as session:
        total = await _count_missing(session, project_id, embedder.model_id, document_ids)
    done = 0
    last_id: uuid.UUID | None = None
    while True:
        if check_cancel is not None:
            await check_cancel()
        keyset = "" if last_id is None else "AND c.id > :last "
        params: dict[str, Any] = {"p": project_id, "m": embedder.model_id, "n": size}
        if last_id is not None:
            params["last"] = last_id
        within = _in_documents(document_ids, params)
        async with sessionmaker() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT c.id, coalesce(c.embed_text, c.text) AS body FROM chunks c "
                        f"WHERE c.project_id = :p {keyset}{within}"
                        "AND NOT EXISTS (SELECT 1 FROM chunk_embeddings e "
                        "WHERE e.chunk_id = c.id AND e.model_id = :m) "
                        "ORDER BY c.id LIMIT :n"
                    ),
                    params,
                )
            ).all()
        if not rows:
            break
        ids = [row.id for row in rows]
        last_id = ids[-1]
        report.batches += 1
        try:
            vectors = await _embed_with_retry(embedder, [row.body for row in rows])
            async with sessionmaker() as session:
                await store_embeddings(session, embedder, ids, vectors)
                await session.commit()
        except (ProviderError, VectorError) as exc:
            report.failed += len(ids)
            report.failures.append(
                BatchFailure(report.batches - 1, len(ids), str(exc), [str(i) for i in ids])
            )
            logger.warning(
                "embedding batch failed",
                extra={"project_id": str(project_id), "model": embedder.model_id, "size": len(ids)},
            )
        else:
            report.embedded += len(ids)
        done += len(ids)
        if on_progress is not None:
            await on_progress(done, total)
    return report


async def count_truncated(
    sessionmaker: SessionMaker,
    project_id: uuid.UUID,
    embedder: Embedder,
    *,
    document_ids: Sequence[uuid.UUID] | None = None,
) -> int | None:
    """How many of the project's chunks (or of those of `document_ids`) are longer than
    `embedder` reads (their vector covers the start only). 0 for a model that does not cut its
    input, None when it could not be counted."""
    if not isinstance(embedder, TruncatingEmbedder):
        return 0
    total = 0
    last_id: uuid.UUID | None = None
    while True:
        keyset = "" if last_id is None else "AND c.id > :last "
        params: dict[str, Any] = {"p": project_id, "n": batch_size_for(embedder)}
        if last_id is not None:
            params["last"] = last_id
        within = _in_documents(document_ids, params)
        async with sessionmaker() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT c.id, coalesce(c.embed_text, c.text) AS body FROM chunks c "
                        f"WHERE c.project_id = :p {keyset}{within}ORDER BY c.id LIMIT :n"
                    ),
                    params,
                )
            ).all()
        if not rows:
            return total
        last_id = rows[-1].id
        try:
            total += await embedder.count_truncated([row.body for row in rows])
        except ProviderError:
            logger.warning(
                "truncated chunks not counted",
                extra={"project_id": str(project_id), "model": embedder.model_id},
            )
            return None


async def _count_missing(
    session: AsyncSession,
    project_id: uuid.UUID,
    model_id: str,
    document_ids: Sequence[uuid.UUID] | None = None,
) -> int:
    params: dict[str, Any] = {"p": project_id, "m": model_id}
    within = _in_documents(document_ids, params)
    row = await session.execute(
        text(
            f"SELECT count(*) FROM chunks c WHERE c.project_id = :p {within}AND NOT EXISTS "
            "(SELECT 1 FROM chunk_embeddings e WHERE e.chunk_id = c.id AND e.model_id = :m)"
        ),
        params,
    )
    return int(row.scalar_one())


@dataclass(frozen=True)
class SimilarHit:
    chunk_id: uuid.UUID
    score: float


async def search_similar(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    model_id: str,
    dim: int,
    vector: Sequence[float],
    limit: int,
    document_id: uuid.UUID | None = None,
) -> tuple[list[SimilarHit], str]:
    """Nearest chunks of the project for `model_id` by cosine distance (score = 1 - distance), and
    how they were found: "hnsw" or "exact". The search is `PgSearchBackend.vector_search`."""
    vector_literal(vector, dim)  # raises `VectorError`
    backend = PgSearchBackend(session, project_id, model_id, dim)
    filters = None if document_id is None else RetrievalFilters(document_ids=(document_id,))
    hits, used_index = await backend.nearest(vector, limit, filters, report_index=True)
    similar = [SimilarHit(hit.chunk_id, hit.score) for hit in hits]
    return similar, "hnsw" if used_index else "exact"


def uses_ann_index(dim: int) -> bool:
    """Whether this dimension has an HNSW index (searches of a large project can then use it)."""
    from retrivex.db.models.chunk import INDEXED_DIMENSIONS

    return dim in INDEXED_DIMENSIONS and dim <= HNSW_MAX_DIMENSION


def embedder_for(model_id: str, settings: Settings) -> Embedder:
    """`get_embedder` (raises `ProviderUnavailable`); one place for the chunk services."""
    return get_embedder(model_id, settings)
