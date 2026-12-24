"""The sweep: chunk, embed, index, retrieve, rerank and score every cell of a `SweepSpec`.

Every cell runs the same code as the API: the chunker registry (`chunk_text`), the embedders, the
retrieval strategy registry against a `MemorySearchBackend` (decision D18) and the reranker
registry's `build`. Relevance is span based (`bench.golden.is_relevant`, 50% overlap, D20) so
chunkers with different boundaries compare fairly. Unanswerable items (no evidence, so no span)
never enter the hit, MRR, nDCG or recall averages: they are scored separately by the top-1 score
of the final ranking.

Metrics per cell (over the answerable items): hit@k for each k, MRR@10, nDCG@10 and recall@5,
plus hit and MRR within an equal budget of retrieved characters (`hit@2000c`, `mrr@2000c`),
because at a fixed k a configuration with large chunks reads more text than one with small ones.
An item that no chunk of the cell can satisfy (`unreachable_items`) counts as 0, never dropped.
Latency covers retrieval plus reranking for one query and excludes the query embedding, which is
computed once per model (and cached on disk with the chunk embeddings).
"""

from __future__ import annotations

import hashlib
import math
import re
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio.to_thread
import numpy as np

from retrivex.bench.config import SweepConfig, SweepError, SweepSpec
from retrivex.bench.golden import (
    AMBIGUOUS_QUOTE,
    ChunkRange,
    CorpusDoc,
    GoldenItem,
    Span,
    is_relevant,
    resolve_items,
)
from retrivex.chunking.base import Chunk, ChunkConfig, ChunkingContext
from retrivex.chunking.bridges import build_context
from retrivex.chunking.registry import chunk_text, get_spec
from retrivex.config import Settings, get_settings
from retrivex.cost import estimate as cost_estimate
from retrivex.cost.pricing import UnknownModelError
from retrivex.errors import AppError, is_spending_limit
from retrivex.evaluation.metrics import hit_rate_at_k, ndcg_at_k, reciprocal_rank
from retrivex.evaluation.top1 import raw_top1
from retrivex.providers.embeddings.base import Embedder, batched, get_embedder
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLM
from retrivex.providers.llm.fake import FakeLLM
from retrivex.rerank import registry as rerank_registry
from retrivex.rerank.base import Reranker, RerankerError
from retrivex.retrieval import registry as retrieval_registry
from retrivex.retrieval.augment import Augmenter
from retrivex.retrieval.base import (
    DEFAULT_PARENT_SIZE,
    DEFAULT_WINDOW,
    EmbedFailure,
    RetrievalError,
    RetrievalRequest,
    RetrievedChunk,
    SearchBackend,
)
from retrivex.retrieval.memory_backend import MemoryChunk, MemorySearchBackend
from retrivex.retrieval.sentence_window import document_windows
from retrivex.retrieval.strategies import parent_span

NAMESPACE = uuid.UUID("0b6f4d3e-7a1c-4c52-9d0e-3f5a8b2c1e77")
RECALL_K = 5
NDCG_K = 10
MRR_K = 10
BUDGET_CHARS = 2000  # retrieved characters every configuration is allowed in the budget metrics
BUDGET_HIT = f"hit@{BUDGET_CHARS}c"
BUDGET_MRR = f"mrr@{BUDGET_CHARS}c"
# Strategies that return a window around a chunk instead of the chunk.
WINDOW_STRATEGIES = ("parent_document", "sentence_window")
QUERY_COST_TOP_K = 5
COST_QUERIES = 1000  # the per-cell cost compares ingest plus this many queries

Progress = Callable[["SweepProgress"], None]


@dataclass(frozen=True)
class SweepProgress:
    done: int
    total: int
    label: str


# -- embedding cache -----------------------------------------------------------------------------


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class EmbeddingCache:
    """Embeddings on disk keyed by `sha256(text)` per model (`<dir>/<model>.npz`).

    With no directory the cache lives in memory for the run. Float64 is stored so a cached run is
    bit-identical to an uncached one.
    """

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory
        self._vectors: dict[str, dict[str, list[float]]] = {}
        self._dirty: set[str] = set()
        self.hits = 0
        self.misses = 0

    @staticmethod
    def _file_name(model: str) -> str:
        return re.sub(r"[^A-Za-z0-9._-]+", "_", model) + ".npz"

    def _load(self, model: str) -> dict[str, list[float]]:
        if model in self._vectors:
            return self._vectors[model]
        store: dict[str, list[float]] = {}
        if self.directory is not None:
            path = self.directory / self._file_name(model)
            if path.is_file():
                with np.load(path, allow_pickle=False) as data:
                    keys = [str(k) for k in data["keys"]]
                    matrix = data["vectors"]
                    store = {k: matrix[i].tolist() for i, k in enumerate(keys)}
        self._vectors[model] = store
        return store

    def get(self, model: str, key: str) -> list[float] | None:
        return self._load(model).get(key)

    def put(self, model: str, key: str, vector: list[float]) -> None:
        self._load(model)[key] = vector
        self._dirty.add(model)

    def save(self) -> None:
        if self.directory is None:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        for model in sorted(self._dirty):
            store = self._vectors[model]
            keys = sorted(store)
            np.savez_compressed(
                self.directory / self._file_name(model),
                keys=np.asarray(keys),
                vectors=np.asarray([store[k] for k in keys], dtype=np.float64),
            )
        self._dirty.clear()

    async def embed_documents(self, embedder: Embedder, texts: Sequence[str]) -> list[list[float]]:
        """Vectors for `texts` (in order); only texts not yet cached reach the embedder."""
        keys = [_digest(t) for t in texts]
        missing: dict[str, str] = {}
        for key, text in zip(keys, texts, strict=True):
            if self.get(embedder.model_id, key) is None:
                missing.setdefault(key, text)
        self.hits += len(texts) - len(missing)
        self.misses += len(missing)
        pending = list(missing.items())
        for batch in batched(pending, max(embedder.batch_size, 1)):
            vectors = await embedder.embed_documents([text for _, text in batch])
            for (key, _), vector in zip(batch, vectors, strict=True):
                self.put(embedder.model_id, key, [float(v) for v in vector])
        return [self._load(embedder.model_id)[k] for k in keys]

    async def embed_query(self, embedder: Embedder, text: str) -> list[float]:
        # A query instruction changes the vector, so it is part of the key.
        key = "q:" + _digest(getattr(embedder, "query_instruction", "") + text)
        cached = self.get(embedder.model_id, key)
        if cached is not None:
            self.hits += 1
            return cached
        self.misses += 1
        vector = [float(v) for v in await embedder.embed_query(text)]
        self.put(embedder.model_id, key, vector)
        return vector


# -- result records ------------------------------------------------------------------------------


@dataclass
class ConfigResult:
    """The scores of one cell. `status` is `ok` or `failed` (then `error` says why and the
    metric fields are empty); a cell never disappears from the results."""

    id: str
    label: str
    chunker: dict[str, Any]
    embedding_model: str
    retriever: dict[str, Any]
    reranker: dict[str, Any]
    status: str = "ok"
    error: str | None = None
    metrics: dict[str, float] = field(default_factory=dict)
    per_group: dict[str, dict[str, float]] = field(default_factory=dict)
    latency_ms: dict[str, float] = field(default_factory=dict)
    chunks: dict[str, float] = field(default_factory=dict)
    cost: dict[str, float | None] = field(default_factory=dict)
    unanswerable: dict[str, float | int | str | None] = field(default_factory=dict)
    quality: dict[str, int] = field(default_factory=dict)
    # The providers that took part in ranking: the reranker's, and the language model's when it
    # was called (`fake` is the stub).
    scored_by: list[str] = field(default_factory=list)


@dataclass
class SweepRun:
    spec: SweepSpec
    configs: list[ConfigResult]
    documents: list[str]
    corpus_chars: int
    golden_counts: dict[str, int]
    providers: dict[str, Any]
    cache_hits: int = 0
    cache_misses: int = 0


# -- scoring (pure) ------------------------------------------------------------------------------


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile (`q` in 0-100); 0.0 for no values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100.0 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def ranking_labels(
    ranking: Sequence[RetrievedChunk], names: Mapping[uuid.UUID, str], spans: Sequence[Span]
) -> list[bool]:
    """Relevance of each ranked chunk, by span overlap (chunks wrapped as `ChunkRange`)."""
    return [
        is_relevant(ChunkRange(names.get(c.document_id, ""), c.start_char, c.end_char), spans)
        for c in ranking
    ]


def span_recall(
    ranking: Sequence[RetrievedChunk], names: Mapping[uuid.UUID, str], spans: Sequence[Span], k: int
) -> float:
    """Share of the item's evidence spans that some chunk of the first `k` satisfies."""
    top = [ChunkRange(names.get(c.document_id, ""), c.start_char, c.end_char) for c in ranking[:k]]
    if not spans:
        return 0.0
    return sum(1 for span in spans if any(is_relevant(c, [span]) for c in top)) / len(spans)


def within_budget(
    ranking: Sequence[RetrievedChunk], names: Mapping[uuid.UUID, str], budget: int = BUDGET_CHARS
) -> list[ChunkRange]:
    """The first `budget` retrieved characters of the ranking, in rank order. The chunk that
    crosses the budget is cut there, so chunkers of every size read the same amount of text."""
    out: list[ChunkRange] = []
    left = budget
    for chunk in ranking:
        if left <= 0:
            break
        end = chunk.end_char
        if len(chunk.text) > left:
            end = min(end, chunk.start_char + left)
        out.append(ChunkRange(names.get(chunk.document_id, ""), chunk.start_char, end))
        left -= len(chunk.text)
    return out


def budget_metrics(
    ranking: Sequence[RetrievedChunk], names: Mapping[uuid.UUID, str], spans: Sequence[Span]
) -> dict[str, float]:
    """Hit and reciprocal rank of one answerable item within the character budget."""
    labels = [is_relevant(c, spans) for c in within_budget(ranking, names)]
    return {
        BUDGET_HIT: float(any(labels)),
        BUDGET_MRR: reciprocal_rank(labels, len(labels)) if labels else 0.0,
    }


def max_disjoint(windows: Sequence[tuple[int, int]]) -> int:
    """How many of the ranges can be returned together: the window strategies drop or merge a
    result that overlaps a better one."""
    count, free_from = 0, 0
    for start, end in sorted(windows, key=lambda w: (w[1], w[0])):
        if start >= free_from:
            count, free_from = count + 1, end
    return count


def item_metrics(
    labels: Sequence[bool], relevant_chunks: int, k_values: Sequence[int]
) -> dict[str, float]:
    """hit@k, MRR@10 and nDCG@10 of one answerable item.

    `relevant_chunks` is how many results a perfect ranking could hold: the relevant chunks of
    the whole index, or the relevant non-overlapping windows for a window strategy. The ideal is
    never below the relevant results actually ranked (a merged window can satisfy an item no
    single chunk does), so nDCG is 0 only when nothing relevant was returned.
    """
    out = {f"hit@{k}": hit_rate_at_k(list(labels), k) for k in k_values}
    out[f"mrr@{MRR_K}"] = reciprocal_rank(list(labels), MRR_K)
    top = list(labels[:NDCG_K])
    top += [False] * (NDCG_K - len(top))
    padded = top + [True] * max(relevant_chunks - sum(top), 0)
    ndcg = ndcg_at_k(padded, NDCG_K) if relevant_chunks > 0 or any(top) else None
    out[f"ndcg@{NDCG_K}"] = 0.0 if ndcg is None else ndcg
    return out


# -- corpus and golden ---------------------------------------------------------------------------


def prepare_items(
    spec: SweepSpec, docs: Sequence[CorpusDoc], items: Sequence[GoldenItem]
) -> tuple[list[CorpusDoc], list[GoldenItem]]:
    """The corpus documents and golden items selected by the spec, with spans resolved.

    Raises `SweepError` when an item names a document that is not in `docs`, or a quote of a
    selected item is not in its document's text or is there more than once. Items left out by
    `spec.documents` or `spec.groups` are dropped: that is what those filters are for.
    """
    selected = [d for d in docs if spec.documents is None or d.name in spec.documents]
    if spec.documents is not None:
        unknown = sorted(set(spec.documents) - {d.name for d in docs})
        if unknown:
            raise SweepError(f"sweep documents not in the corpus: {unknown}")
    present = {d.name for d in docs}
    orphans = [i.id for i in items if i.doc is not None and i.doc not in present]
    if orphans:
        raise SweepError(
            f"{len(orphans)} item(s) name a document that is not in the corpus: "
            f"{', '.join(orphans[:10])}"
        )
    names = {d.name for d in selected}
    kept = [
        i
        for i in items
        if (spec.groups is None or i.group in spec.groups) and (i.doc is None or i.doc in names)
    ]
    resolution = resolve_items(kept, {d.name: d.text for d in selected})
    if not resolution.ok:
        missing = ", ".join(f"{item}#{index}" for item, index in resolution.unresolved[:10])
        raise SweepError(
            f"{len(resolution.unresolved)} evidence quote(s) not found in the corpus: {missing}"
        )
    if resolution.ambiguous:
        repeated = ", ".join(f"{item}#{index}" for item, index in resolution.ambiguous[:10])
        raise SweepError(f"{AMBIGUOUS_QUOTE}: {repeated}")
    if not any(i.answerable for i in resolution.items):
        raise SweepError("the golden set has no answerable item for this sweep")
    return selected, resolution.items


def golden_counts(items: Sequence[GoldenItem]) -> dict[str, int]:
    counts = {"total": len(items), "answerable": 0, "unanswerable": 0, "curated": 0, "synthetic": 0}
    for item in items:
        counts["answerable" if item.answerable else "unanswerable"] += 1
        counts[item.source] += 1
    return counts


# -- the sweep -----------------------------------------------------------------------------------


@dataclass
class _Index:
    backend: MemorySearchBackend
    names: dict[uuid.UUID, str]
    ranges: list[ChunkRange]
    ids: list[uuid.UUID]
    documents: dict[uuid.UUID, str]  # document id -> full text
    count: int
    avg_chars: float


def _doc_id(seed: int, name: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"{seed}:doc:{name}")


async def _chunk_corpus(
    docs: Sequence[CorpusDoc],
    config: ChunkConfig,
    embedder: Embedder,
    llm: LLM,
) -> dict[str, list[Chunk]]:
    spec = get_spec(config.method)
    base = get_spec(config.base_method) if config.method == "contextual" else None
    needs_embedder = spec.needs_embedder or (base is not None and base.needs_embedder)
    out: dict[str, list[Chunk]] = {}
    for doc in docs:
        if spec.needs_llm or needs_embedder:
            context = build_context(
                embedder=embedder if needs_embedder else None,
                llm=llm if spec.needs_llm else None,
                llm_model=llm.default_model if spec.needs_llm else None,
                title=doc.title,
            )
        else:
            context = ChunkingContext(title=doc.title)
        context.metadata = dict(doc.metadata)
        context.doc_sha = _digest(doc.text)
        out[doc.name] = await anyio.to_thread.run_sync(chunk_text, doc.text, config, context)
    return out


async def _build_index(
    spec: SweepSpec,
    docs: Sequence[CorpusDoc],
    chunks: Mapping[str, list[Chunk]],
    embedder: Embedder,
    cache: EmbeddingCache,
) -> _Index:
    project_id = uuid.uuid5(NAMESPACE, f"{spec.seed}:project")
    rows: list[tuple[CorpusDoc, Chunk, str]] = []
    for doc in docs:
        for chunk in chunks[doc.name]:
            embed_text = str(chunk.metadata.get("embed_text") or chunk.text)
            rows.append((doc, chunk, embed_text))
    vectors = await cache.embed_documents(embedder, [text for _, _, text in rows])
    memory: list[MemoryChunk] = []
    ranges: list[ChunkRange] = []
    for (doc, chunk, embed_text), vector in zip(rows, vectors, strict=True):
        metadata = {k: v for k, v in chunk.metadata.items() if k != "embed_text"}
        memory.append(
            MemoryChunk(
                chunk_id=uuid.uuid5(NAMESPACE, f"{spec.seed}:chunk:{doc.name}:{chunk.index}"),
                project_id=project_id,
                document_id=_doc_id(spec.seed, doc.name),
                chunk_index=chunk.index,
                text=chunk.text,
                start_char=chunk.start_char,
                end_char=chunk.end_char,
                vector=vector,
                embed_text=embed_text if embed_text != chunk.text else None,
                metadata=metadata,
                file_type=doc.name.rsplit(".", 1)[-1].lower(),
            )
        )
        ranges.append(ChunkRange(doc.name, chunk.start_char, chunk.end_char))
    texts = {_doc_id(spec.seed, d.name): d.text for d in docs}
    backend = MemorySearchBackend(memory, project_id, documents=texts)
    return _Index(
        backend=backend,
        names={_doc_id(spec.seed, d.name): d.name for d in docs},
        ranges=ranges,
        ids=[m.chunk_id for m in memory],
        documents=texts,
        count=len(memory),
        avg_chars=mean([len(m.text) for m in memory]),
    )


async def relevant_result_counts(
    backend: SearchBackend,
    *,
    ids: Sequence[uuid.UUID],
    names: Mapping[uuid.UUID, str],
    documents: Mapping[uuid.UUID, str],
    ranges: Sequence[ChunkRange],
    retriever: Mapping[str, Any],
    items: Sequence[GoldenItem],
) -> dict[str, int]:
    """Per answerable item, how many results a perfect ranking of this retriever could hold.

    `retriever` is `{name, params}`; `ids` and `ranges` are every chunk of the index and
    `documents` the text of each document (the nDCG ideal of the sweep and of an evaluation).
    """
    params = retriever["params"]
    wrapped = (retriever["name"], params.get("base_method"))
    used = {*wrapped, *(params.get("children") or ())} & set(WINDOW_STRATEGIES)
    answerable = [i for i in items if i.answerable]
    chunk_counts = {i.id: sum(1 for r in ranges if is_relevant(r, i.spans)) for i in answerable}
    if not used:
        return chunk_counts
    windows: dict[str, dict[uuid.UUID, list[tuple[int, int]]]] = {}
    if "parent_document" in used:
        size = int(params.get("parent_size", DEFAULT_PARENT_SIZE))
        spans: dict[uuid.UUID, list[tuple[int, int]]] = defaultdict(list)
        for chunk in await backend.get_chunks(ids):
            spans[chunk.document_id].append(await parent_span(backend, chunk, size))
        windows["parent_document"] = spans
    if "sentence_window" in used:
        window = int(params.get("window", DEFAULT_WINDOW))
        windows["sentence_window"] = {
            doc: document_windows(text, window) for doc, text in documents.items()
        }
    counts: dict[str, int] = {}
    for item in answerable:
        per_kind = [
            sum(
                max_disjoint(
                    [
                        (start, end)
                        for start, end in ranges
                        if is_relevant(ChunkRange(names[doc], start, end), item.spans)
                    ]
                )
                for doc, ranges in by_doc.items()
            )
            for by_doc in windows.values()
        ]
        # A retriever that only returns windows never returns bare chunks.
        if not set(wrapped) & set(WINDOW_STRATEGIES):
            per_kind.append(chunk_counts[item.id])
        counts[item.id] = max(per_kind)
    return counts


async def _relevant_results(
    index: _Index, retriever: Mapping[str, Any], items: Sequence[GoldenItem]
) -> dict[str, int]:
    return await relevant_result_counts(
        index.backend,
        ids=index.ids,
        names=index.names,
        documents=index.documents,
        ranges=index.ranges,
        retriever=retriever,
        items=items,
    )


def _embed_function(embedder: Embedder) -> Callable[[Sequence[str]], Any]:
    async def embed(texts: Sequence[str]) -> list[list[float]]:
        try:
            return await embedder.embed_documents(list(texts))
        except ProviderError as exc:
            raise EmbedFailure(exc.reason) from exc

    return embed


def _estimate_cost(config: SweepConfig, corpus_chars: int) -> dict[str, float | None]:
    try:
        ingest = cost_estimate.ingestion(
            corpus_chars, config.chunker.chunk_size, config.chunker.overlap, config.embedding_model
        ).total_ingestion_cost
        per_query = cost_estimate.query(
            top_k=QUERY_COST_TOP_K,
            embedding_model=config.embedding_model,
            rerank=config.reranker.enabled,
            generate=False,
        ).per_query_cost
    except UnknownModelError:
        return {"ingest_usd": None, "per_query_usd": None, "total_usd": None}
    return {
        "ingest_usd": ingest,
        "per_query_usd": per_query,
        "total_usd": round(ingest + per_query * COST_QUERIES, 6),
    }


async def _run_cell(
    spec: SweepSpec,
    config: SweepConfig,
    index: _Index,
    items: Sequence[GoldenItem],
    query_vectors: Mapping[str, list[float]],
    embedder: Embedder,
    llm: LLM,
    settings: Settings,
    corpus_chars: int,
    relevant_chunks: Mapping[str, int],
) -> ConfigResult:
    result = ConfigResult(
        id=config.config_id,
        label=config.label,
        chunker=config.chunker.model_dump(mode="json"),
        embedding_model=config.embedding_model,
        retriever=config.retriever.model_dump(mode="json"),
        reranker=config.reranker.model_dump(mode="json"),
    )
    try:
        info = retrieval_registry.get_info(config.retriever.name)
        strategy = retrieval_registry.get_strategy(config.retriever.name)
        reranker: Reranker | None = None
        if config.reranker.enabled:
            reranker = rerank_registry.build(
                config.reranker.name,
                config.reranker.model,
                dict(config.reranker.parameters),
                rerank_registry.BuildContext(settings=settings, llm=llm),
            )
    except (RetrievalError, RerankerError, AppError) as exc:
        result.status = "failed"
        result.error = f"{type(exc).__name__}: {getattr(exc, 'message', str(exc))}"
        return result

    params = dict(config.retriever.params)
    top_k = spec.candidates if reranker is not None else spec.depth
    # The same breadth with and without a reranker, or the reranker's effect would contain a
    # candidate-pool effect. It is at least twice `top_k`, so MMR always has a choice.
    fetch_k = int(params.pop("fetch_k", spec.breadth))
    augmenter = Augmenter(llm) if info.needs_llm else None
    embed = _embed_function(embedder)

    recall_ks = sorted({RECALL_K, *spec.recall_ks})
    per_item: list[tuple[GoldenItem, dict[str, float]]] = []
    top1_unanswerable: list[float] = []
    top1_answerable: list[float] = []
    top1_scale: str | None = None
    latencies: list[float] = []
    degraded = failed = budget_short = 0
    first_error = ""
    scored_by: set[str] = set()
    for item in items:
        started = time.perf_counter()
        rerank_kind: str | None = None
        try:
            request = RetrievalRequest(
                query=item.question,
                query_vector=query_vectors[item.id],
                top_k=top_k,
                fetch_k=fetch_k,
                embed=embed,
                augmenter=augmenter,
                **params,
            )
            retrieved = await strategy(index.backend, request)
            if augmenter is not None:
                scored_by.add(llm.provider)
            ranking = list(retrieved.chunks)
            degraded += retrieved.status == "degraded"
            if reranker is not None:
                reranked = await reranker.rerank(item.question, ranking, spec.depth)
                ranking = list(reranked.items)
                rerank_kind = reranked.score_kind
                degraded += reranked.status != "ok"
                scored_by.add(reranked.provider)
                if reranked.usage.calls:  # a model call of any stage or wrapped reranker
                    scored_by.add(llm.provider)
            ranking = ranking[: spec.depth]
        except (RetrievalError, RerankerError, ProviderError, EmbedFailure) as exc:
            failed += 1
            first_error = first_error or type(exc).__name__  # never its message
            continue  # no ranking: it must not be scored, nor reach the top-1 figures
        latencies.append((time.perf_counter() - started) * 1000.0)
        top1, scale = raw_top1(ranking, rerank_kind)
        top1_scale = top1_scale or scale
        if top1 is not None:
            (top1_answerable if item.answerable else top1_unanswerable).append(top1)
        if not item.answerable:
            continue
        budget_short += sum(len(c.text) for c in ranking) < BUDGET_CHARS
        labels = ranking_labels(ranking, index.names, item.spans)
        metrics = item_metrics(labels, relevant_chunks[item.id], spec.k_values)
        for k in recall_ks:
            metrics[f"recall@{k}"] = span_recall(ranking, index.names, item.spans, k)
        metrics.update(budget_metrics(ranking, index.names, item.spans))
        per_item.append((item, metrics))

    answerable = [i for i in items if i.answerable]
    result.scored_by = sorted(scored_by)
    result.quality = {
        "answerable_items": len(answerable),
        "unreachable_items": sum(1 for i in answerable if relevant_chunks[i.id] == 0),
        "budget_short_queries": budget_short,
        "degraded_queries": degraded,
        "failed_queries": failed,
    }
    if failed:  # a mean over the queries that happened to work would not be this cell's score
        result.status = "failed"
        result.error = f"{failed} of {len(items)} queries failed ({first_error})"
        return result

    names = [
        *(f"hit@{k}" for k in spec.k_values),
        f"mrr@{MRR_K}",
        f"ndcg@{NDCG_K}",
        *(f"recall@{k}" for k in recall_ks),
        BUDGET_HIT,
        BUDGET_MRR,
    ]
    result.metrics = {n: mean([m[n] for _, m in per_item]) for n in names}
    grouped: dict[str, list[dict[str, float]]] = defaultdict(list)
    for item, metrics in per_item:
        grouped[item.group].append(metrics)
    result.per_group = {
        group: {"items": float(len(rows)), **{n: mean([m[n] for m in rows]) for n in names}}
        for group, rows in sorted(grouped.items())
    }
    result.latency_ms = {
        "p50": percentile(latencies, 50),
        "p95": percentile(latencies, 95),
        "mean": mean(latencies),
    }
    result.chunks = {"count": index.count, "avg_chars": index.avg_chars}
    result.cost = _estimate_cost(config, corpus_chars)
    # With no scale ever seen (nothing retrieved, or rank-only scores) there is no figure.
    if top1_scale is None:
        top1_unanswerable, top1_answerable = [], []
    result.unanswerable = {
        "count": sum(1 for i in items if not i.answerable),
        "score_scale": top1_scale,
        "top1_score_mean": mean(top1_unanswerable) if top1_unanswerable else None,
        "top1_score_max": max(top1_unanswerable) if top1_unanswerable else None,
        "answerable_top1_score_mean": mean(top1_answerable) if top1_answerable else None,
    }
    return result


def _failed_cell(config: SweepConfig, error: str) -> ConfigResult:
    return ConfigResult(
        id=config.config_id,
        label=config.label,
        chunker=config.chunker.model_dump(mode="json"),
        embedding_model=config.embedding_model,
        retriever=config.retriever.model_dump(mode="json"),
        reranker=config.reranker.model_dump(mode="json"),
        status="failed",
        error=error,
    )


async def run_sweep(
    spec: SweepSpec,
    docs: Sequence[CorpusDoc],
    items: Sequence[GoldenItem],
    *,
    settings: Settings | None = None,
    llm: LLM | None = None,
    cache: EmbeddingCache | None = None,
    progress: Progress | None = None,
) -> SweepRun:
    """Run every cell of `spec`. `items` must be resolved (`prepare_items`).

    `llm` defaults to the offline `FakeLLM`, so a sweep is deterministic and free unless the
    caller passes a real model; the run records which one was used.
    """
    cfg = settings or get_settings()
    model_llm: LLM = llm or FakeLLM()
    embedding_cache = cache or EmbeddingCache()
    selected, resolved = prepare_items(spec, docs, items)
    corpus_chars = sum(len(d.text) for d in selected)
    total = spec.size
    done = 0
    results: list[ConfigResult] = []
    providers: dict[str, Any] = {
        "embedding": {},
        "llm": {"provider": model_llm.provider, "model": model_llm.default_model},
    }

    def tick(label: str, count: int = 1) -> None:
        nonlocal done
        done += count
        if progress is not None:
            progress(SweepProgress(done, total, label))

    embedders: dict[str, Embedder | str] = {}
    for model in spec.embedding_models:
        try:
            embedders[model] = get_embedder(model, cfg)
            providers["embedding"][model] = embedders[model].provider  # type: ignore[union-attr]
        except AppError as exc:
            embedders[model] = f"embedding model unavailable: {exc.message}"
            providers["embedding"][model] = None

    query_vectors: dict[str, dict[str, list[float]]] = {}
    for model, embedder in embedders.items():
        if isinstance(embedder, str):
            continue
        query_vectors[model] = {
            item.id: await embedding_cache.embed_query(embedder, item.question) for item in resolved
        }

    cells_per_index = len(spec.retrievers) * len(spec.rerankers)
    configs = list(spec.configs())
    for start in range(0, len(configs), cells_per_index):
        group = configs[start : start + cells_per_index]
        head = group[0]
        embedder_or_error = embedders[head.embedding_model]
        if isinstance(embedder_or_error, str):
            results.extend(_failed_cell(c, embedder_or_error) for c in group)
            tick(head.label, len(group))
            continue
        try:
            chunks = await _chunk_corpus(selected, head.chunker, embedder_or_error, model_llm)
            index = await _build_index(spec, selected, chunks, embedder_or_error, embedding_cache)
        except (SweepError, ProviderError, AppError, ValueError) as exc:
            if isinstance(exc, AppError) and is_spending_limit(exc):
                raise  # it ends the sweep, as it does while the cells are evaluated
            error = f"{type(exc).__name__}: {getattr(exc, 'message', str(exc))}"
            results.extend(_failed_cell(c, error) for c in group)
            tick(head.label, len(group))
            continue
        for config in group:
            results.append(
                await _run_cell(
                    spec,
                    config,
                    index,
                    resolved,
                    query_vectors[config.embedding_model],
                    embedder_or_error,
                    model_llm,
                    cfg,
                    corpus_chars,
                    await _relevant_results(
                        index, config.retriever.model_dump(mode="json"), resolved
                    ),
                )
            )
            tick(config.label)
    embedding_cache.save()
    return SweepRun(
        spec=spec,
        configs=results,
        documents=[d.name for d in selected],
        corpus_chars=corpus_chars,
        golden_counts=golden_counts(resolved),
        providers=providers,
        cache_hits=embedding_cache.hits,
        cache_misses=embedding_cache.misses,
    )
