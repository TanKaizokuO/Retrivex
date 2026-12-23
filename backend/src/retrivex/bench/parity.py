"""Benchmark against product: the same golden questions on both `SearchBackend`s.

The benchmark searches in memory (BM25); the product searches Postgres (`ts_rank_cd`). This runs
every answerable golden question through the keyword and hybrid strategies on both, over the same
chunks and vectors, and reports MRR@10, recall@10 and hit@10 for each, so a reader can see how far
the in-memory benchmark is from the product (decision D18).

The rows are written inside the caller's transaction and never committed here: the caller rolls
back, so no database is left changed. The schema must already be migrated.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import anyio.to_thread
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.bench import report
from retrivex.bench.config import SweepError
from retrivex.bench.golden import AMBIGUOUS_QUOTE, CorpusDoc, GoldenItem, resolve_items
from retrivex.bench.sweep import NAMESPACE, mean, ranking_labels, span_recall
from retrivex.chunking.base import ChunkConfig, ChunkingContext
from retrivex.chunking.registry import chunk_text
from retrivex.db.models.chunk import Chunk, ChunkEmbedding
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.evaluation.metrics import hit_rate_at_k, reciprocal_rank
from retrivex.ingest.validation import detect_file_type
from retrivex.providers.embeddings.base import Embedder, batched
from retrivex.retrieval.base import DEFAULT_ALPHA, RetrievalRequest, SearchBackend
from retrivex.retrieval.memory_backend import MemoryChunk, MemorySearchBackend
from retrivex.retrieval.pg_backend import PgSearchBackend
from retrivex.retrieval.strategies import hybrid, keyword
from retrivex.services.chunking_service import chunk_rows

KIND = "backend_parity"
TOP_K = 10
# The product's default chunking.
CHUNKING = ChunkConfig(method="recursive", chunk_size=512, overlap=50)
STRATEGIES = {"keyword": keyword, "hybrid": hybrid}
BACKENDS = ("memory", "postgres")
METRICS = (f"mrr@{TOP_K}", f"recall@{TOP_K}", f"hit@{TOP_K}")


def _uid(name: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"parity:{name}")


async def _load(
    session: AsyncSession, docs: Sequence[CorpusDoc], embedder: Embedder
) -> tuple[PgSearchBackend, MemorySearchBackend, dict[uuid.UUID, str], int]:
    """The corpus chunked once, stored in Postgres and held in memory with the same ids."""
    owner = User(id=_uid("owner"), email="parity@example.invalid", password_hash="x")
    session.add(owner)
    await session.flush()
    project = Project(id=_uid("project"), owner_id=owner.id, name="backend parity")
    session.add(project)
    await session.flush()

    memory: list[MemoryChunk] = []
    names: dict[uuid.UUID, str] = {}
    rows: list[dict[str, Any]] = []
    for doc in docs:
        document = Document(
            id=_uid(f"doc:{doc.name}"),
            owner_id=owner.id,
            project_id=project.id,
            filename=doc.name,
            original_filename=doc.name,
            file_path=f"parity/{doc.name}",
            file_type=detect_file_type(doc.name),
            extracted_text=doc.text,
            status="ready",
        )
        session.add(document)
        names[document.id] = doc.name
        context = ChunkingContext(title=doc.title)
        context.metadata = dict(doc.metadata)
        chunks = await anyio.to_thread.run_sync(chunk_text, doc.text, CHUNKING, context)
        for row in chunk_rows(document, chunks, CHUNKING, "parity"):
            row["id"] = _uid(f"chunk:{doc.name}:{row['chunk_index']}")
            rows.append(row)
    await session.flush()

    vectors: list[list[float]] = []
    for batch in batched(rows, max(embedder.batch_size, 1)):
        vectors += await embedder.embed_documents([r["embed_text"] or r["text"] for r in batch])
    await session.execute(insert(Chunk), rows)
    await session.execute(
        insert(ChunkEmbedding),
        [
            {
                "chunk_id": r["id"],
                "model_id": embedder.model_id,
                "dim": len(v),
                "provider": embedder.provider,
                "embedding": [float(x) for x in v],
            }
            for r, v in zip(rows, vectors, strict=True)
        ],
    )
    for row, vector in zip(rows, vectors, strict=True):
        memory.append(
            MemoryChunk(
                chunk_id=row["id"],
                project_id=project.id,
                document_id=row["document_id"],
                chunk_index=row["chunk_index"],
                text=row["text"],
                start_char=row["start_char"],
                end_char=row["end_char"],
                vector=[float(x) for x in vector],
                embed_text=row["embed_text"],
                metadata=row["chunk_metadata"],
            )
        )
    return (
        PgSearchBackend(session, project.id, embedder.model_id, len(vectors[0])),
        MemorySearchBackend(memory, project.id),
        names,
        len(memory),
    )


async def run_parity(
    session: AsyncSession,
    docs: Sequence[CorpusDoc],
    items: Sequence[GoldenItem],
    embedder: Embedder,
    *,
    corpus: str,
    golden: str,
) -> dict[str, Any]:
    """The parity `results.json` document. `session` is left with uncommitted rows: roll it back."""
    resolution = resolve_items(items, {d.name: d.text for d in docs})
    if not resolution.ok:
        raise SweepError(f"{len(resolution.unresolved)} evidence quote(s) not found in the corpus")
    if resolution.ambiguous:
        repeated = ", ".join(f"{item}#{index}" for item, index in resolution.ambiguous[:10])
        raise SweepError(f"{AMBIGUOUS_QUOTE}: {repeated}")
    answerable = [i for i in resolution.items if i.answerable]
    if not answerable:
        raise SweepError("the golden set has no answerable item")
    pg, memory, names, chunk_count = await _load(session, docs, embedder)
    backends: dict[str, SearchBackend] = {"memory": memory, "postgres": pg}

    scores: dict[str, dict[str, list[dict[str, float]]]] = {
        s: {b: [] for b in BACKENDS} for s in STRATEGIES
    }
    no_keyword_hit = {b: 0 for b in BACKENDS}
    for item in answerable:
        vector = await embedder.embed_query(item.question)
        for strategy_name, strategy in STRATEGIES.items():
            for backend_name, backend in backends.items():
                result = await strategy(
                    backend,
                    RetrievalRequest(
                        query=item.question,
                        query_vector=vector,
                        top_k=TOP_K,
                        alpha=DEFAULT_ALPHA,
                    ),
                )
                labels = ranking_labels(result.chunks, names, item.spans)
                scores[strategy_name][backend_name].append(
                    {
                        METRICS[0]: reciprocal_rank(labels, TOP_K),
                        METRICS[1]: span_recall(result.chunks, names, item.spans, TOP_K),
                        METRICS[2]: hit_rate_at_k(labels, TOP_K),
                    }
                )
                if strategy_name == "keyword" and not result.chunks:
                    no_keyword_hit[backend_name] += 1

    return {
        "schema_version": 1,
        "kind": KIND,
        "environment": {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "git_sha": report.git_sha(),
            "embedding_providers": {embedder.model_id: embedder.provider},
            "corpus": corpus,
            "golden": golden,
            "documents": [d.name for d in docs],
            "label_source": "agent-curated (not human labels)",
        },
        "chunking": CHUNKING.model_dump(mode="json"),
        "chunks": chunk_count,
        "questions": len(answerable),
        "top_k": TOP_K,
        "alpha": DEFAULT_ALPHA,
        "results": {
            s: {b: {m: mean([row[m] for row in scores[s][b]]) for m in METRICS} for b in BACKENDS}
            for s in STRATEGIES
        },
        "questions_without_keyword_hit": no_keyword_hit,
    }


def render_parity(document: dict[str, Any]) -> str:
    """`results.md` of a parity run."""
    env = document["environment"]
    lines = [
        "# Postgres against in-memory search",
        "",
        f"- Commit {env['git_sha']}, generated {env['generated_at']}.",
        f"- Embeddings {env['embedding_providers']}; labels {env['label_source']}.",
        f"- {document['questions']} answerable questions, {document['chunks']} chunks, top "
        f"{document['top_k']}, hybrid alpha {document['alpha']}.",
        f"- Questions with no keyword result: {document['questions_without_keyword_hit']}.",
        "",
        "| strategy | backend | " + " | ".join(METRICS) + " |",
        "|---|---|" + "---|" * len(METRICS),
    ]
    for strategy, backends in document["results"].items():
        for backend, metrics in backends.items():
            values = " | ".join(f"{metrics[m]:.3f}" for m in METRICS)
            lines.append(f"| {strategy} | {backend} | {values} |")
    lines.append("")
    return "\n".join(lines)
