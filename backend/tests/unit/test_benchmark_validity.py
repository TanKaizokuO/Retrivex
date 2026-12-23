"""What the benchmark and the rerankers measure (review of 2026-12-23, section A).

covers: X-BEN-03, F-EVL-10, F-RET-04, F-RRK-06, F-RRK-07, F-RRK-08, F-EVL-09
"""

import asyncio
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from retrivex.bench import sweep as sweep_module
from retrivex.bench.config import SweepSpec, load_sweep
from retrivex.bench.golden import CorpusDoc, GoldenItem, Span, load_corpus, load_golden
from retrivex.bench.sweep import SweepRun, item_metrics, prepare_items, run_sweep
from retrivex.chunking.base import ChunkConfig
from retrivex.evaluation import runner
from retrivex.evaluation.metrics import is_supported
from retrivex.evaluation.top1 import raw_top1
from retrivex.providers.embeddings.hash import HashEmbedder
from retrivex.providers.llm.fake import FakeLLM
from retrivex.rerank import registry as rerank_registry
from retrivex.rerank.bm25 import BM25Reranker
from retrivex.rerank.cross_encoder import CrossEncoderReranker
from retrivex.rerank.llm import LLMListwiseReranker, LLMPointwiseReranker, parse_permutation
from retrivex.rerank.simple import DiversityReranker
from retrivex.retrieval.base import RetrievalRequest, RetrievedChunk, candidate_pool
from retrivex.retrieval.memory_backend import MemoryChunk, MemorySearchBackend
from retrivex.retrieval.strategies import hybrid, keyword, parent_document

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "samples" / "corpus"
GOLDEN = ROOT / "samples" / "golden" / "acme.jsonl"


def sweep(spec: SweepSpec, docs: Sequence[CorpusDoc], items: Sequence[GoldenItem]) -> SweepRun:
    selected, resolved = prepare_items(spec, docs, items)
    return asyncio.run(run_sweep(spec, selected, resolved))


def spec(**changes: Any) -> SweepSpec:
    data: dict[str, Any] = {
        "name": "t",
        "chunkers": [{"method": "recursive", "chunk_size": 512, "overlap": 50}],
        "retrievers": [{"name": "semantic"}],
        "rerankers": ["none"],
    }
    data.update(changes)
    return SweepSpec.model_validate(data)


# -- MMR has candidates to choose from ------------------------------------------------------------


def test_mmr_hands_a_reranker_a_different_set_from_semantic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[frozenset[uuid.UUID]]] = []
    build = rerank_registry.build

    def spying_build(*args: Any, **kwargs: Any) -> Any:
        inner = build(*args, **kwargs)
        calls: list[frozenset[uuid.UUID]] = []
        seen.append(calls)

        class Spy:
            name = inner.name

            async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> Any:
                calls.append(frozenset(i.chunk_id for i in items))
                return await inner.rerank(query, items, top_k)

        return Spy()

    monkeypatch.setattr(rerank_registry, "build", spying_build)
    both = spec(retrievers=[{"name": "semantic"}, {"name": "mmr"}], rerankers=["bm25"])
    sweep(both, load_corpus(CORPUS), load_golden(GOLDEN))
    semantic, mmr = seen
    assert all(len(s) == len(m) == both.candidates for s, m in zip(semantic, mmr, strict=True))
    differing = sum(s != m for s, m in zip(semantic, mmr, strict=True))
    assert differing > len(semantic) // 2


# -- one candidate pool, whoever asks ------------------------------------------------------------


def test_unreranked_ranking_is_the_start_of_what_a_reranker_receives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[list[uuid.UUID]] = []
    returned: list[list[uuid.UUID]] = []
    build = rerank_registry.build
    raw_top1 = sweep_module.raw_top1

    def spying_build(*args: Any, **kwargs: Any) -> Any:
        inner = build(*args, **kwargs)

        class Spy:
            name = inner.name

            async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> Any:
                received.append([i.chunk_id for i in items])
                return await inner.rerank(query, items, top_k)

        return Spy()

    def spying_top1(ranking: Sequence[RetrievedChunk], kind: str | None = None) -> Any:
        if kind is None:
            returned.append([c.chunk_id for c in ranking])
        return raw_top1(ranking, kind)

    monkeypatch.setattr(rerank_registry, "build", spying_build)
    monkeypatch.setattr(sweep_module, "raw_top1", spying_top1)
    docs, items = load_corpus(CORPUS), load_golden(GOLDEN)
    for name in ("semantic", "keyword", "hybrid", "mmr"):
        received.clear()
        returned.clear()
        sweep(spec(retrievers=[{"name": name}], rerankers=["none", "bm25"]), docs, items)
        assert len(returned) == len(received) == len(items), name
        differing = sum(a != b[: len(a)] for a, b in zip(returned, received, strict=True))
        assert differing == 0, f"{name}: {differing} of {len(items)} questions differ"


async def test_hybrid_top_5_does_not_depend_on_top_k() -> None:
    docs, items = load_corpus(CORPUS), load_golden(GOLDEN)
    embedder = HashEmbedder("retrivex-hash-384", 384)
    config = ChunkConfig(method="recursive", chunk_size=512, overlap=50)
    chunks = await sweep_module._chunk_corpus(docs, config, embedder, FakeLLM())
    index = await sweep_module._build_index(
        spec(), docs, chunks, embedder, sweep_module.EmbeddingCache()
    )
    for item in items:
        vector = (await embedder.embed_documents([item.question]))[0]
        first: list[list[uuid.UUID]] = []
        for top_k in (5, 10, 20):
            request = RetrievalRequest(query=item.question, query_vector=vector, top_k=top_k)
            found = await hybrid(index.backend, request)
            first.append([c.chunk_id for c in found.chunks][:5])
        assert first[0] == first[1] == first[2], item.id


@pytest.mark.parametrize(
    ("top_k", "fetch_k", "pool"),
    [(5, 20, 40), (20, 20, 40), (30, 20, 60), (100, 20, 200), (5, 200, 200), (100, 200, 200)],
)
def test_candidate_pool(top_k: int, fetch_k: int, pool: int) -> None:
    assert candidate_pool(top_k, fetch_k) == pool


def test_the_committed_sweeps_have_one_breadth_each() -> None:
    sweeps = ROOT / "bench" / "sweeps"
    assert load_sweep(sweeps / "default.json").breadth == 40
    assert load_sweep(sweeps / "contextual_ab.json").breadth == 80


def test_a_retriever_fetch_k_below_the_breadth_is_refused() -> None:
    with pytest.raises(ValueError, match="fetch_k must be at least 40"):
        spec(retrievers=[{"name": "mmr", "params": {"fetch_k": 20}}])
    assert spec(retrievers=[{"name": "mmr", "params": {"fetch_k": 60}}]).breadth == 40


# -- an equal budget of retrieved characters ------------------------------------------------------


def test_equal_character_budget_metrics() -> None:
    from retrivex.bench.sweep import budget_metrics, within_budget

    doc = uuid.UUID(int=1)

    def chunks(size: int, count: int) -> list[RetrievedChunk]:
        return [
            RetrievedChunk(uuid.UUID(int=i), doc, "x" * size, i * size, (i + 1) * size, {}, 1.0)
            for i in range(count)
        ]

    names = {doc: "a"}
    span = [Span(doc="a", start=2100, end=2200)]
    # Rank 3 of 1024-character chunks starts past 2,000 characters; rank 5 of 512-character
    # chunks too.
    assert budget_metrics(chunks(1024, 5), names, span) == {"hit@2000c": 0.0, "mrr@2000c": 0.0}
    assert budget_metrics(chunks(512, 8), names, span)["hit@2000c"] == 0.0
    # The chunk crossing the budget is cut, not counted whole and not dropped.
    cut = within_budget(chunks(1024, 3), names)
    assert [(c.start_char, c.end_char) for c in cut] == [(0, 1024), (1024, 2000)]
    early = [Span(doc="a", start=1100, end=1200)]
    assert budget_metrics(chunks(512, 8), names, early) == {
        "hit@2000c": 1.0,
        "mrr@2000c": pytest.approx(1 / 3),
    }
    assert budget_metrics([], names, early) == {"hit@2000c": 0.0, "mrr@2000c": 0.0}


def test_sweep_cells_carry_the_budget_metrics() -> None:
    run = sweep(
        spec(
            chunkers=[{"method": "recursive", "chunk_size": 1024, "overlap": 100}],
            retrievers=[{"name": "keyword"}],
        ),
        load_corpus(CORPUS),
        load_golden(GOLDEN),
    )
    metrics = run.configs[0].metrics
    # At most two 1024-character chunks fit, so this is stricter than hit@10.
    assert 0.0 < metrics["hit@2000c"] < metrics["hit@10"]
    assert 0.0 < metrics["mrr@2000c"] <= metrics["hit@2000c"]


# -- the unanswerable figure is a raw score -------------------------------------------------------


def test_unanswerable_top1_is_the_raw_score_of_the_leg() -> None:
    run = sweep(
        spec(
            retrievers=[
                {"name": "semantic"},
                {"name": "keyword"},
                {"name": "hybrid", "params": {"alpha": 0.7}},
            ]
        ),
        load_corpus(CORPUS),
        load_golden(GOLDEN),
    )
    semantic, keywords, hybrid = (c.unanswerable for c in run.configs)
    assert 0.0 < semantic["top1_score_mean"] < 0.9  # a cosine, not the normalised 1.0
    assert hybrid["top1_score_mean"] == pytest.approx(semantic["top1_score_mean"], abs=0.05)
    assert keywords["top1_score_mean"] > 1.0  # BM25
    assert [u["score_scale"] for u in (semantic, keywords, hybrid)] == [
        "cosine",
        "keyword",
        "cosine",
    ]


def test_unanswerable_top1_is_dropped_where_the_score_is_only_a_rank() -> None:
    run = sweep(
        spec(retrievers=[{"name": "ensemble"}], rerankers=["none", "rrf"]),
        load_corpus(CORPUS),
        load_golden(GOLDEN),
    )
    for cell in run.configs:
        assert cell.status == "ok", cell.error
        assert cell.unanswerable["top1_score_mean"] is None
        assert cell.unanswerable["count"] == 5


def test_evaluation_records_the_raw_top1() -> None:
    item = GoldenItem(id="q", group="g", question="Which port?")
    hit = RetrievedChunk(
        uuid.UUID(int=1), uuid.UUID(int=2), "t", 0, 1, {}, 1.0, {"vector": 0.21, "vector_norm": 1.0}
    )
    assert runner.score_retrieval(item, [hit], {}, 0).info["top1_score"] == 0.21
    fused = hit.with_(scores={"rrf": 0.03})
    assert runner.score_retrieval(item, [fused], {}, 0).info["top1_score"] is None


# -- nDCG's ideal and window strategies -----------------------------------------------------------


def test_top1_is_the_first_results_score_not_the_best_in_the_list() -> None:
    def hit(i: int, **scores: float) -> RetrievedChunk:
        return RetrievedChunk(uuid.UUID(int=i), uuid.UUID(int=1), "x", 0, 1, {}, 1.0, scores)

    # A hybrid ranking puts a strong keyword match first; a later result has the higher cosine.
    ranking = [hit(1, vector=0.21, keyword=4.0), hit(2, vector=0.63)]
    assert raw_top1(ranking) == (0.21, "cosine")
    # A first result the vector leg did not find has no cosine: no figure, not another scale.
    assert raw_top1([hit(1, keyword=4.0), hit(2, vector=0.63)]) == (None, None)


def test_ndcg_is_never_zero_with_a_hit() -> None:
    assert item_metrics([False, True], relevant_chunks=0, k_values=[5])["ndcg@10"] > 0.0
    assert item_metrics([True], relevant_chunks=0, k_values=[5])["ndcg@10"] == 1.0


TEXT = " ".join(f"Sentence number {i} speaks about the zebra enclosure." for i in range(12))


def window_case(start: int, end: int, chunk_size: int, overlap: int) -> dict[str, float]:
    """One question whose evidence is `TEXT[start:end]`, answered by a parent window that holds
    the whole document: the perfect ranking."""
    doc = CorpusDoc(name="a.txt", group="g", title="A", text=TEXT)
    item = GoldenItem(id="q", group="g", question="zebra", evidence=[TEXT[start:end]], doc="a.txt")
    run = sweep(
        spec(
            chunkers=[{"method": "fixed", "chunk_size": chunk_size, "overlap": overlap}],
            retrievers=[{"name": "parent_document"}],
        ),
        [doc],
        [item],
    )
    assert run.configs[0].status == "ok", run.configs[0].error
    return run.configs[0].metrics


def test_window_ndcg_when_no_single_chunk_holds_the_evidence() -> None:
    metrics = window_case(0, 450, 150, 0)
    assert metrics["hit@1"] == 1.0 and metrics["ndcg@10"] == 1.0


def test_window_ndcg_when_overlapping_chunks_share_the_evidence() -> None:
    metrics = window_case(110, 180, 200, 100)  # inside the overlap of the first two chunks
    assert metrics["hit@1"] == 1.0 and metrics["ndcg@10"] == 1.0


# -- reply parsing --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "size", "first"),
    [
        ("Ranking of the 10 passages: [3,1,2]", 10, [2, 0, 1]),
        ("Here are the 4 passages ranked: 3 > 1 > 2", 4, [2, 0, 1]),
        ("Order of the 5 passages: [3] > [1] > [2]", 5, [2, 0, 1]),
        ("Of the 5 passages only [2] is relevant.", 5, [1]),
        ("3 1 2", 3, [2, 0, 1]),
    ],
)
def test_a_count_in_the_reply_is_not_a_passage_number(
    reply: str, size: int, first: list[int]
) -> None:
    order = parse_permutation(reply, size)
    assert order is not None and order[: len(first)] == first


@pytest.mark.parametrize(
    ("reply", "supported"),
    [("**Yes**", True), ("_yes_.", True), ('"Yes"', True), ("> Yes", True), ("**No**", False)],
)
def test_a_verdict_in_markdown_is_read(reply: str, supported: bool) -> None:
    assert is_supported(reply) is supported


# -- rerankers score what the retriever indexed ---------------------------------------------------

CONTEXT = "Refund policy of the Acme shop"
PLAIN = "Customers have 30 days."
OTHER = "Refund requests are logged by support."
PROJECT = uuid.UUID(int=7)


def contextual_backend() -> MemorySearchBackend:
    rows = [(PLAIN, f"{CONTEXT}\n\n{PLAIN}"), (OTHER, None)]
    return MemorySearchBackend(
        [
            MemoryChunk(
                chunk_id=uuid.UUID(int=i + 1),
                project_id=PROJECT,
                document_id=uuid.UUID(int=i + 1),
                chunk_index=0,
                text=text,
                start_char=0,
                end_char=len(text),
                vector=[1.0, float(i)],
                embed_text=embed_text,
            )
            for i, (text, embed_text) in enumerate(rows)
        ],
        PROJECT,
    )


async def candidates() -> list[RetrievedChunk]:
    found = await keyword(contextual_backend(), RetrievalRequest(query="refund policy"))
    return sorted(found.chunks, key=lambda c: c.text != OTHER)  # the plain chunk goes in first


async def test_bm25_reranker_scores_the_context_and_returns_the_text_unchanged() -> None:
    result = await BM25Reranker().rerank("refund policy", await candidates(), 2)
    assert [c.text for c in result.items] == [PLAIN, OTHER]


async def test_model_rerankers_receive_the_context(monkeypatch: pytest.MonkeyPatch) -> None:
    items = await candidates()
    prompts: list[str] = []

    class Recording(FakeLLM):
        async def complete(self, messages: Any, **kwargs: Any) -> Any:
            prompts.append(str(messages))
            return await super().complete(messages, **kwargs)

    for reranker in (LLMPointwiseReranker(Recording()), LLMListwiseReranker(Recording())):
        prompts.clear()
        result = await reranker.rerank("refund policy", items, 2)
        assert any(CONTEXT in p for p in prompts), reranker.name
        assert {c.text for c in result.items} == {PLAIN, OTHER}

    embedded: list[str] = []

    class RecordingEmbedder(HashEmbedder):
        async def embed_documents(self, texts: Any) -> Any:
            embedded.extend(texts)
            return await super().embed_documents(texts)

    await DiversityReranker(RecordingEmbedder("retrivex-hash-384", 384)).rerank(
        "refund policy", items, 2
    )
    assert f"{CONTEXT}\n\n{PLAIN}" in embedded

    scored: list[str] = []

    def predict(self: CrossEncoderReranker, query: str, texts: list[str]) -> list[float]:
        scored.extend(texts)
        return [1.0] * len(texts)

    monkeypatch.setattr(rerank_registry, "sentence_transformers_installed", lambda: True)
    monkeypatch.setattr(
        "retrivex.rerank.cross_encoder.sentence_transformers_installed", lambda: True
    )
    monkeypatch.setattr(CrossEncoderReranker, "_predict", predict)
    await CrossEncoderReranker().rerank("refund policy", items, 2)
    assert f"{CONTEXT}\n\n{PLAIN}" in scored


async def test_a_parent_window_keeps_the_context_of_its_hit() -> None:
    result = await parent_document(
        contextual_backend(), RetrievalRequest(query="q", query_vector=[1.0, 0.0])
    )
    top = result.chunks[0]
    assert top.text == PLAIN and top.ranking_text == f"{CONTEXT}\n\n{PLAIN}"


# -- the report says what it could not measure ----------------------------------------------------


async def test_report_marks_groups_where_mmr_cannot_differ_and_shows_the_budget_and_parity() -> (
    None
):
    from retrivex.bench import calibrate, report

    small = spec(
        retrievers=[{"name": "semantic"}, {"name": "mmr"}],
        rerankers=["none", "bm25"],
        groups=["code", "policy"],
    )
    document = await calibrate.run_calibration(
        small, load_corpus(CORPUS), load_golden(GOLDEN), corpus="corpus", golden="acme.jsonl"
    )
    document["headline"] = calibrate.headline_view(document)
    side = {"mrr@10": 0.5, "recall@10": 0.6, "hit@10": 0.6}
    parity = {
        "kind": "backend_parity",
        "environment": {"embedding_providers": {"retrivex-hash-384": "retrivex"}},
        "chunking": {"method": "recursive", "chunk_size": 512, "overlap": 50},
        "chunks": 66,
        "questions": 75,
        "top_k": 10,
        "alpha": 0.7,
        "results": {"keyword": {"memory": {**side, "mrr@10": 0.8}, "postgres": side}},
    }
    text = report.render_benchmark_report([document], [], [parity])
    mmr = text.split("## Where MMR could not differ")[1].split("\n## ")[0]
    assert "\u2021" in mmr and "do not test MMR" in mmr
    assert "| keyword | 0.800 | 0.500 |" in text
    assert "## What was wrong with the earlier numbers" in text
    assert "without a reranker | with BM25 rerank" in text
    assert "MRR@2000c" in text and "within 2,000 retrieved characters" in text
    assert text.index("## Result") < text.index("## What was wrong") < text.index("## Read this")
