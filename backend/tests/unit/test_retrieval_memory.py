"""Retrieval core on the in-memory backend: the shared contract plus unit-level checks.

covers: F-RET-01, F-RET-02, F-RET-03, F-RET-04, F-RET-05, F-RET-09, F-RET-17
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Awaitable, Callable

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

import retrieval_contract as contract
from retrivex.errors import install_error_handlers
from retrivex.retrieval.base import (
    RetrievalError,
    RetrievalRequest,
    RetrievedChunk,
)
from retrivex.retrieval.memory_backend import (
    BM25_B,
    BM25_K1,
    MemoryChunk,
    MemorySearchBackend,
    _contains,
    tokenize,
)
from retrivex.retrieval.registry import (
    available_names,
    get_info,
    get_strategy,
    list_strategies,
    resolve_name,
)
from retrivex.retrieval.strategies import hybrid, mmr_order, normalise_minmax, semantic


@pytest.fixture(scope="module")
def env() -> contract.ContractEnv:
    corpus = contract.build_corpus()
    return contract.ContractEnv(
        corpus,
        lambda project_id: MemorySearchBackend(
            corpus.chunks, project_id, documents=corpus.document_texts()
        ),
    )


@pytest.mark.parametrize("case", contract.CASES, ids=lambda c: c.__name__)
async def test_contract(
    case: Callable[[contract.ContractEnv], Awaitable[None]], env: contract.ContractEnv
) -> None:
    await case(env)


# --- registry (F-RET-17) -----------------------------------------------------------------------

SPEC_KEYS = {
    "hybrid", "mmr", "parent_document", "hyde", "multi_query", "query_expansion",
    "sentence_window", "contextual_compression", "self_query", "metadata_filter", "time_weighted",
    "ensemble", "sub_query", "step_back", "adaptive", "corrective", "document_summary",
}  # fmt: skip
L1 = {
    "contextual_compression", "self_query", "time_weighted", "sub_query", "step_back", "adaptive",
    "corrective", "document_summary",
}  # fmt: skip


def test_registry_lists_all_17_spec_keys_plus_the_base_methods() -> None:
    # covers: F-RET-17
    names = {i.name for i in list_strategies()}
    assert names >= SPEC_KEYS and names - SPEC_KEYS == {"semantic", "keyword"}
    assert len([i for i in list_strategies() if i.in_guide]) == 18  # D9: 17 keys + keyword
    assert {i.name for i in list_strategies() if i.status == "deferred"} == L1
    assert set(available_names()) == {
        "semantic", "keyword", "hybrid", "mmr", "parent_document", "metadata_filter",
        "hyde", "multi_query", "query_expansion", "sentence_window", "ensemble",
    }  # fmt: skip
    assert not [i for i in list_strategies() if i.status == "planned"]  # P11 built them all
    for info in list_strategies():
        assert info.available == (info.name in available_names())
        assert (info.reason is None) == info.available


def test_registry_unknown_and_unavailable_are_explicit_errors() -> None:
    # covers: F-RET-17
    with pytest.raises(RetrievalError) as unknown:
        get_strategy("nonsense")
    assert unknown.value.reason == "strategy_unknown"
    for name in L1:
        with pytest.raises(RetrievalError) as unavailable:
            get_strategy(name)
        assert unavailable.value.reason == "strategy_unavailable"
        assert unavailable.value.details["strategy"] == name
    assert get_strategy("vector") is get_strategy("semantic")  # spec alias
    assert resolve_name(" Hybrid ") == "hybrid" and get_info("VECTOR").name == "semantic"


def test_registry_errors_are_http_400_with_a_reason() -> None:
    # covers: F-RET-17
    app = FastAPI()
    install_error_handlers(app)

    @app.get("/strategy/{name}")
    async def lookup(name: str) -> dict[str, str]:
        get_strategy(name)
        return {"ok": name}

    client = TestClient(app)
    ok = client.get("/strategy/hybrid")
    assert ok.status_code == 200
    unknown = client.get("/strategy/bogus")
    assert (
        unknown.status_code == 400
        and unknown.json()["error"]["details"]["reason"] == "strategy_unknown"
    )
    unavailable = client.get("/strategy/self_query")
    assert unavailable.status_code == 400
    body = unavailable.json()["error"]
    assert body["code"] == "BAD_REQUEST" and body["details"]["reason"] == "strategy_unavailable"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"top_k": 0}, {"top_k": 101}, {"fetch_k": 0}, {"fetch_k": 201},
        {"alpha": 1.1}, {"alpha": -0.1}, {"mmr_lambda": 2.0}, {"parent_size": 0},
    ],
)  # fmt: skip
def test_request_validation(kwargs: dict[str, float]) -> None:
    with pytest.raises(RetrievalError):
        RetrievalRequest(query="q", **kwargs)  # type: ignore[arg-type]
    assert RetrievalRequest(query="q").top_k == 5


# --- normalisation, hybrid arithmetic with a stub backend -----------------------------------------


def test_minmax_normalisation() -> None:
    # covers: F-RET-03
    assert normalise_minmax([]) == []
    assert normalise_minmax([0.4]) == [1.0]  # a single-element leg is 1
    assert normalise_minmax([0.3, 0.3, 0.3]) == [1.0, 1.0, 1.0]  # all equal is 1
    assert normalise_minmax([2.0, 4.0, 3.0]) == [0.0, 1.0, 0.5]


def _hit(n: int, score: float) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid.UUID(int=n), document_id=uuid.UUID(int=1000), text=f"t{n}",
        start_char=0, end_char=2, metadata={}, score=score,
    )  # fmt: skip


class StubBackend:
    """Fixed legs, for exact arithmetic."""

    def __init__(self, vector: list[RetrievedChunk], keyword: list[RetrievedChunk]) -> None:
        self.vector, self.keyword = vector, keyword
        self.calls: list[tuple[str, int]] = []

    async def vector_search(self, vector, k, filters=None, *, with_vectors=False):  # type: ignore[no-untyped-def]
        self.calls.append(("vector", k))
        return self.vector[:k]

    async def keyword_search(self, query, k, filters=None):  # type: ignore[no-untyped-def]
        self.calls.append(("keyword", k))
        return self.keyword[:k]

    async def get_chunks(self, ids):  # type: ignore[no-untyped-def]
        return []

    async def neighbors(self, chunk_id, before, after):  # type: ignore[no-untyped-def]
        return []


async def test_hybrid_worked_example_alpha_07() -> None:
    # covers: F-RET-03
    stub = StubBackend(
        vector=[_hit(1, 0.9), _hit(2, 0.5), _hit(3, 0.1)],
        keyword=[_hit(2, 8.0), _hit(4, 4.0)],
    )
    request = RetrievalRequest(query="q", query_vector=[1.0], top_k=3, alpha=0.7)
    result = await hybrid(stub, request)
    assert stub.calls == [("vector", 40), ("keyword", 40)]  # the candidate pool per leg
    by_id = {c.chunk_id.int: c for c in result.chunks}
    # vector norm: 1 -> 1.0, 2 -> 0.5, 3 -> 0.0; keyword norm: 2 -> 1.0, 4 -> 0.0
    assert math.isclose(by_id[1].score, 0.7 * 1.0)
    assert math.isclose(by_id[2].score, 0.7 * 0.5 + 0.3 * 1.0)
    assert [c.chunk_id.int for c in result.chunks] == [1, 2, 3]  # 0.7, 0.65, then 0 vs 0 by id
    assert math.isclose(result.chunks[1].score, 0.65)
    assert result.chunks[1].scores["vector"] == 0.5
    assert result.chunks[1].scores["keyword_norm"] == 1.0


async def test_alpha_extremes_run_one_leg_and_single_result_scores_one() -> None:
    # covers: F-RET-03, F-RET-01, F-RET-02
    stub = StubBackend(vector=[_hit(1, 0.42)], keyword=[_hit(9, 3.0), _hit(8, 3.0)])
    vec = await hybrid(stub, RetrievalRequest(query="q", query_vector=[1.0], alpha=1.0))
    assert stub.calls == [("vector", 40)] and vec.chunks[0].score == 1.0 and vec.status == "ok"
    stub.calls.clear()
    key = await hybrid(stub, RetrievalRequest(query="q", query_vector=[1.0], alpha=0.0))
    assert stub.calls == [("keyword", 40)]
    assert [c.score for c in key.chunks] == [1.0, 1.0]  # equal scores normalise to 1
    assert [c.chunk_id.int for c in key.chunks] == [8, 9]  # ties break by chunk id


async def test_semantic_without_embedding_is_empty_and_degraded() -> None:
    # covers: F-RET-01
    stub = StubBackend([_hit(1, 0.5)], [])
    result = await semantic(stub, RetrievalRequest(query="q"))
    assert result.chunks == [] and result.status == "degraded" and stub.calls == []


# --- BM25 -----------------------------------------------------------------------------------------


def _mem(text: str, index: int, vec: list[float] | None = None, **kw: object) -> MemoryChunk:
    doc = uuid.UUID(int=77)
    return MemoryChunk(
        chunk_id=uuid.UUID(int=index + 1), project_id=contract.PROJECT_A, document_id=doc,
        chunk_index=index, text=text, start_char=index * 100, end_char=index * 100 + len(text),
        vector=vec, **kw,  # type: ignore[arg-type]
    )  # fmt: skip


def test_bm25_worked_example() -> None:
    # covers: F-RET-02
    chunks = [
        _mem("apple banana apple", 0),
        _mem("banana cherry", 1),
        _mem("cherry cherry cherry date", 2),
    ]
    backend = MemorySearchBackend(chunks, contract.PROJECT_A)
    n, avg = 3, (3 + 2 + 4) / 3
    idf = math.log(1 + (n - 1 + 0.5) / (1 + 0.5))  # "apple" is in one chunk
    expected = idf * 2 * (BM25_K1 + 1) / (2 + BM25_K1 * (1 - BM25_B + BM25_B * 3 / avg))
    scores = backend.bm25_scores("apple")
    assert scores[1] == 0.0 and scores[2] == 0.0
    assert math.isclose(scores[0], expected)
    assert (BM25_K1, BM25_B) == (1.2, 0.75)


async def test_keyword_search_tokenisation_and_empty_queries() -> None:
    # covers: F-RET-02
    backend = MemorySearchBackend([_mem("The Boiling pastas, sauced!", 0)], contract.PROJECT_A)
    assert tokenize("The Boiling pastas, sauced!") == ["boil", "pasta", "sauc"]
    assert [c.chunk_id.int for c in await backend.keyword_search("BOIL pasta", 5)] == [1]
    for query in ("", "   ", "!!! ???", "the of and"):
        assert await backend.keyword_search(query, 5) == []
    assert await backend.keyword_search("boil", 0) == []


def test_contextual_chunks_are_keyword_indexed_with_their_context() -> None:
    # covers: F-RET-02
    plain = _mem("It rises quickly.", 0)
    ctx = _mem("It rises quickly.", 1, embed_text="Bread baking. It rises quickly.")
    backend = MemorySearchBackend([plain, ctx], contract.PROJECT_A)
    scores = backend.bm25_scores("bread")
    assert scores[0] == 0.0 and scores[1] > 0.0


# --- filters, vectors ---------------------------------------------------------------------------


def test_jsonb_containment_semantics() -> None:
    # covers: F-RET-09
    assert _contains({"a": 1, "b": {"c": [1, 2, 3]}}, {"b": {"c": [3, 1]}})
    assert not _contains({"a": 1}, {"a": 2}) and not _contains({"a": 1}, {"b": 1})
    assert _contains({"a": 1}, {}) and not _contains([1], {"a": 1})


async def test_vector_search_edge_cases() -> None:
    # covers: F-RET-04
    a = _mem("a", 0, [1.0, 0.0])
    zero = _mem("b", 1, [0.0, 0.0])  # a stored zero vector is never a match, never an error
    none = _mem("c", 2, None)
    backend = MemorySearchBackend([a, zero, none], contract.PROJECT_A)
    hits = await backend.vector_search([1.0, 0.0], 5)
    assert [h.chunk_id.int for h in hits] == [1, 2] and hits[1].score == 0.0
    assert await backend.vector_search([0.0, 0.0], 5) == []
    assert await MemorySearchBackend([none], contract.PROJECT_A).vector_search([1.0], 5) == []
    withv = await backend.vector_search([1.0, 0.0], 1, with_vectors=True)
    assert withv[0].vector == (1.0, 0.0)
    with pytest.raises(RetrievalError):
        await backend.vector_search([float("nan"), 0.0], 5)


def test_mmr_order_is_zero_vector_safe() -> None:
    # covers: F-RET-04
    sims = [0.9, 0.0, 0.5]
    unit = np.array([[1.0, 0.0], [0.0, 0.0], [0.6, 0.8]])
    assert mmr_order(sims, unit, 3, 0.5)[0] == 0
    assert sorted(mmr_order(sims, unit, 3, 0.5)) == [0, 1, 2]
    assert mmr_order([], np.zeros((0, 2)), 3, 0.5) == []


@settings(max_examples=60, deadline=None)
@given(
    vectors=st.lists(st.lists(st.floats(-1, 1), min_size=3, max_size=3), min_size=1, max_size=12),
    lam=st.floats(0, 1),
    top_k=st.integers(1, 15),
)
def test_mmr_order_properties(vectors: list[list[float]], lam: float, top_k: int) -> None:
    # covers: F-RET-04
    matrix = np.asarray(vectors, dtype=np.float64)
    norms = np.linalg.norm(matrix, axis=1)
    unit = np.divide(matrix, norms[:, None], out=np.zeros_like(matrix), where=norms[:, None] > 0)
    sims = sorted((float(v) for v in unit @ unit[0]), reverse=True)
    order = mmr_order(sims, unit, top_k, lam)
    assert len(order) == min(top_k, len(vectors)) and len(set(order)) == len(order)
    assert order[0] == 0 and all(0 <= i < len(vectors) for i in order)


async def test_neighbors_stay_in_the_document() -> None:
    other = MemoryChunk(
        chunk_id=uuid.UUID(int=500), project_id=contract.PROJECT_A, document_id=uuid.UUID(int=78),
        chunk_index=1, text="x", start_char=0, end_char=1,
    )  # fmt: skip
    backend = MemorySearchBackend(
        [_mem("a", 0), _mem("b", 1), _mem("c", 2), other], contract.PROJECT_A
    )
    near = await backend.neighbors(uuid.UUID(int=2), 5, 5)
    assert [c.chunk_id.int for c in near] == [1, 3]


# --- review B1 / A5 leftovers -------------------------------------------------------------------


async def test_mmr_at_top_k_20_chooses_from_more_than_semantic_returns() -> None:
    """With `fetch_k` = `top_k`, MMR returned the semantic set (review B1-1)."""
    vocabulary = ["kettle", "steam", "pot", "lid", "stove", "salt", "pasta", "rice", "egg", "tea"]
    texts = [f"boil water {vocabulary[i % 10]} {vocabulary[i // 10]} note{i}" for i in range(100)]
    chunks = [_mem(t, i, contract.hash_embed(t, contract.DIM)) for i, t in enumerate(texts)]
    backend = MemorySearchBackend(chunks, contract.PROJECT_A)
    req = contract.request("boil water", top_k=20)
    near = await semantic(backend, req)
    diverse = await get_strategy("mmr")(backend, req)
    assert len(near.chunks) == len(diverse.chunks) == 20
    assert {c.chunk_id for c in diverse.chunks} != {c.chunk_id for c in near.chunks}


@pytest.mark.parametrize(
    ("query", "text"),
    [
        ("机器学习", "机器学习是人工智能的一个分支。"),
        ("人工智能", "机器学习是人工智能的一个分支。"),
        ("кошка", "Маленькая кошка спит на окне."),
        ("Café", "The café opens at nine."),
        ("プログラム", "このプログラムは便利です。"),
    ],
)
async def test_keyword_search_reads_words_of_any_script(query: str, text: str) -> None:
    chunks = [_mem(text, 0), _mem("Nothing to see here.", 1)]
    hits = await MemorySearchBackend(chunks, contract.PROJECT_A).keyword_search(query, 5)
    assert [h.text for h in hits] == [text]


def test_tokens_keep_accents_marks_and_split_cjk_into_bigrams() -> None:
    assert tokenize("café") == ["café"]
    assert tokenize("cafe\u0301") == ["café"]  # decomposed input
    assert tokenize("हिन्दी भाषा") == ["हिन्दी", "भाषा"]
    assert tokenize("机器学习") == ["机器", "器学", "学习"]
    assert tokenize("GPT模型 v2") == ["gpt", "模型", "v2"]
    assert tokenize("snake_case can't e.g.") == ["snake", "case", "can", "t", "e", "g"]


@pytest.mark.parametrize("method", ["keyword", "hybrid"])
@pytest.mark.parametrize("query", ["???", "the of and to", "🙂"])
async def test_a_query_without_a_searchable_term_is_degraded(method: str, query: str) -> None:
    chunks = [_mem("apple pie", 0, contract.hash_embed("apple pie", contract.DIM))]
    backend = MemorySearchBackend(chunks, contract.PROJECT_A)
    result = await get_strategy(method)(backend, contract.request(query))
    assert result.status == "degraded"
    assert any("no searchable terms" in n for n in result.notes)
    assert "keyword" not in result.legs
