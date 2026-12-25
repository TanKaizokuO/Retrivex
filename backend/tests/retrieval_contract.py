"""Shared retrieval contract: the same cases run against the memory and the Postgres backend.

covers: F-RET-01, F-RET-02, F-RET-03, F-RET-04, F-RET-05, F-RET-06, F-RET-09, F-RET-11, F-RET-17,
F-QRY-05, F-QRY-06, F-QRY-07

`build_corpus()` is a small deterministic corpus (hash-384 embeddings, no model): project A has a
cooking, an astronomy and a gardening document (chunks are overlapping sentence pairs, so parent
expansion has real overlaps to merge), one chunk without a vector, and project B repeats the cooking
sentences so any cross-project leak shows. Each `case_*` receives a `ContractEnv`.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

import numpy as np
import pytest

from retrivex.providers.embeddings.hash import hash_embed
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.fake import FakeLLM
from retrivex.retrieval.augment import Augmenter, TTLCache
from retrivex.retrieval.base import (
    EmbedFailure,
    RetrievalError,
    RetrievalFilters,
    RetrievalRequest,
    RetrievedChunk,
    SearchBackend,
)
from retrivex.retrieval.memory_backend import MemoryChunk
from retrivex.retrieval.registry import available_names, get_strategy
from retrivex.retrieval.strategies import normalise_minmax

DIM = 384
PROJECT_A = uuid.UUID("00000000-0000-0000-0000-00000000000a")
PROJECT_B = uuid.UUID("00000000-0000-0000-0000-00000000000b")

SENTENCES: dict[str, list[str]] = {
    "cooking.txt": [
        "Bring a large pot of salted water to a rolling boil.",
        "Add the pasta and boil it for ten minutes, stirring occasionally.",
        "Drain the pasta and toss it with olive oil, garlic and fresh basil.",
        "A simple tomato sauce simmers slowly with onions and herbs.",
        "Season the sauce with salt and pepper before serving the dish.",
        "Grate parmesan cheese over the hot plate and add a few basil leaves.",
        "Leftover noodles keep in the fridge for two days in a covered bowl.",
        "Fresh pasta cooks faster than dried pasta because it holds more moisture.",
    ],
    "astronomy.md": [
        "A telescope gathers light from distant galaxies and nebulae.",
        "Astronomers measure the redshift of galaxies to estimate cosmic expansion.",
        "Planets follow elliptical orbits around their star under gravity.",
        "A comet grows a bright tail of gas as it nears the sun.",
        "Neutron stars are the dense remnants of massive stellar explosions.",
        "The Milky Way contains hundreds of billions of stars and drifting dust.",
        "Light from far quasars left them billions of years ago.",
        "Eclipses happen when the moon passes between the earth and the sun.",
    ],
    "gardening.md": [
        "Tomato seedlings need strong sunlight and regular watering in spring.",
        "Compost improves the soil and helps roses and beans grow deep roots.",
        "Prune the apple tree in winter to encourage new branches.",
        "Mulch around young shrubs keeps weeds down and holds moisture.",
        "Marigolds planted beside vegetables discourage many garden pests.",
        "Rotate crops every year so the soil does not lose its nutrients.",
        "Water the lawn early in the morning to reduce evaporation.",
        "Sow carrot seeds thinly and cover them with a light layer of soil.",
    ],
}
FILE_TYPES = {"cooking.txt": "txt", "astronomy.md": "md", "gardening.md": "md"}
DATES = {"cooking.txt": "2025-01-10", "astronomy.md": "2024-03-01", "gardening.md": "2023-06-15"}
TOPICS = {"cooking.txt": "cooking", "astronomy.md": "astronomy", "gardening.md": "gardening"}
NOTES_TEXT = "pasta boil water notes without any embedding"
QUERY = "salted water rolling boil"  # all four words are in cooking sentence 0


def _uid(*parts: object) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, "retrivex-contract/" + "/".join(map(str, parts)))


@dataclass
class DocInfo:
    document_id: uuid.UUID
    project_id: uuid.UUID
    filename: str
    file_type: str
    text: str


@dataclass
class Corpus:
    chunks: list[MemoryChunk] = field(default_factory=list)
    docs: dict[uuid.UUID, DocInfo] = field(default_factory=dict)

    def of(self, project_id: uuid.UUID) -> list[MemoryChunk]:
        return [c for c in self.chunks if c.project_id == project_id]

    def filename(self, chunk_id: uuid.UUID) -> str:
        chunk = next(c for c in self.chunks if c.chunk_id == chunk_id)
        return self.docs[chunk.document_id].filename

    def ids(self, project_id: uuid.UUID) -> set[uuid.UUID]:
        return {c.chunk_id for c in self.of(project_id)}

    def document_texts(self) -> dict[uuid.UUID, str]:
        return {d.document_id: d.text for d in self.docs.values()}


def _add_document(
    corpus: Corpus,
    project_id: uuid.UUID,
    filename: str,
    sentences: list[str],
    metadata: dict[str, str],
    embed: bool = True,
) -> None:
    document_id = _uid(project_id, filename)
    spans: list[tuple[int, int]] = []
    cursor = 0
    parts: list[str] = []
    for sentence in sentences:
        spans.append((cursor, cursor + len(sentence)))
        parts.append(sentence)
        cursor += len(sentence) + 1
    text = " ".join(parts)
    corpus.docs[document_id] = DocInfo(
        document_id, project_id, filename, FILE_TYPES.get(filename, "txt"), text
    )
    pairs = max(len(sentences) - 1, 1)
    for k in range(pairs):  # sentence pairs with a stride of one: neighbours overlap
        start = spans[k][0]
        end = spans[min(k + 1, len(spans) - 1)][1]
        chunk_text = text[start:end]
        corpus.chunks.append(
            MemoryChunk(
                chunk_id=_uid(project_id, filename, k),
                project_id=project_id,
                document_id=document_id,
                chunk_index=k,
                text=chunk_text,
                start_char=start,
                end_char=end,
                vector=hash_embed(chunk_text, DIM) if embed else None,
                metadata=dict(metadata),
                file_type=FILE_TYPES.get(filename, "txt"),
            )
        )


def build_corpus() -> Corpus:
    corpus = Corpus()
    for filename, sentences in SENTENCES.items():
        meta = {"topic": TOPICS[filename], "date": DATES[filename]}
        _add_document(corpus, PROJECT_A, filename, sentences, meta)
    notes = DocInfo(_uid(PROJECT_A, "notes.txt"), PROJECT_A, "notes.txt", "txt", NOTES_TEXT)
    corpus.docs[notes.document_id] = notes
    corpus.chunks.append(
        MemoryChunk(
            chunk_id=_uid(PROJECT_A, "notes.txt", 0),
            project_id=PROJECT_A,
            document_id=notes.document_id,
            chunk_index=0,
            text=NOTES_TEXT,
            start_char=0,
            end_char=len(NOTES_TEXT),
            vector=None,  # never embedded: no vector leg may return it
            metadata={"topic": "notes", "date": "2022-01-01"},
            file_type="txt",
        )
    )
    # Project B repeats the cooking text exactly: a leak would put these ids in A's results.
    _add_document(
        corpus,
        PROJECT_B,
        "cooking.txt",
        SENTENCES["cooking.txt"],
        {"topic": "cooking", "date": DATES["cooking.txt"]},
    )
    return corpus


@dataclass
class ContractEnv:
    corpus: Corpus
    backend_for: Callable[[uuid.UUID], SearchBackend]

    @property
    def a(self) -> SearchBackend:
        return self.backend_for(PROJECT_A)


async def embed_texts(texts: Sequence[str]) -> list[list[float]]:
    """The offline embedder as the `embed` service strategies may call."""
    return [hash_embed(t, DIM) for t in texts]


AUGMENTER = Augmenter(FakeLLM(), cache=TTLCache())


def request(query: str = QUERY, **kwargs: object) -> RetrievalRequest:
    """A request with the query embedded, the offline embedder and the fake-LLM augmenter."""
    options: dict[str, object] = {"embed": embed_texts, "augmenter": AUGMENTER}
    options.update(kwargs)
    return RetrievalRequest(query=query, query_vector=hash_embed(query, DIM), **options)  # type: ignore[arg-type]


def _unit(vector: list[float] | tuple[float, ...] | None) -> np.ndarray:
    assert vector is not None
    arr = np.asarray(vector, dtype=np.float64)
    return arr / np.linalg.norm(arr)


def brute_force(corpus: Corpus, query_vector: list[float], k: int) -> list[tuple[uuid.UUID, float]]:
    q = _unit(query_vector)
    sims = [
        (c.chunk_id, float(_unit(c.vector) @ q))
        for c in corpus.of(PROJECT_A)
        if c.vector is not None
    ]
    sims.sort(key=lambda s: (-s[1], s[0].int))
    return sims[:k]


def _ids(chunks: list[RetrievedChunk]) -> list[uuid.UUID]:
    return [c.chunk_id for c in chunks]


# --- cases ------------------------------------------------------------------------------------


async def case_every_available_strategy_ranks_results(env: ContractEnv) -> None:
    """Every available strategy returns non-empty, correctly ranked, project-A-only results."""
    own = env.corpus.ids(PROJECT_A)
    for name in available_names():
        result = await get_strategy(name)(env.a, request(top_k=5))
        chunks = result.chunks
        assert chunks, name
        assert len(chunks) <= 5, name
        assert [c.rank for c in chunks] == list(range(1, len(chunks) + 1)), name
        assert {c.stage for c in chunks} == {name}, name
        assert set(_ids(chunks)) <= own, name
        assert env.corpus.filename(chunks[0].chunk_id) == "cooking.txt", name
        assert all(c.vector is None for c in chunks), name
        if name != "mmr":  # MMR order is the selection order, not the score order
            scores = [c.score for c in chunks]
            assert scores == sorted(scores, reverse=True), name
        assert result.status == "ok", (name, result.notes)


async def case_semantic_matches_brute_force_cosine(env: ContractEnv) -> None:
    """The vector leg ranks exactly like a brute-force cosine scan (F-RET-01)."""
    for query in (QUERY, "telescope galaxies redshift", "compost soil roses"):
        req = request(query, top_k=5)
        assert req.query_vector is not None
        expected = [cid for cid, _ in brute_force(env.corpus, list(req.query_vector), 5)]
        got = await get_strategy("semantic")(env.a, req)
        assert _ids(got.chunks) == expected, query
        raw = await env.a.vector_search(req.query_vector, 5)
        assert [round(c.score, 6) for c in raw] == [
            round(s, 6) for _, s in brute_force(env.corpus, list(req.query_vector), 5)
        ]
        assert got.chunks[0].score == 1.0  # min-max normalised: the best is 1


async def case_unknown_vector_dimension_is_rejected(env: ContractEnv) -> None:
    from retrivex.retrieval.base import VectorShapeError

    try:
        await env.a.vector_search([0.1, 0.2, 0.3], 5)
    except VectorShapeError as exc:
        assert exc.reason == "vector_dimension_mismatch"
    else:
        raise AssertionError("a vector of the wrong length must be rejected")


async def case_punctuation_and_quotes_do_not_error(env: ContractEnv) -> None:
    """Quotes, operators and bare punctuation are plain text for every strategy (F-RET-02)."""
    nasty = [
        '"salted water" -boil',
        "boil: (pasta) & water | 'sauce'!",
        "a'b\\ ) ( :* <-> ::",
        "'",
        '"',
        "!!! ???",
        "   ",
        "' OR 1=1; DROP TABLE chunks; --",
        "water\x00boil" if False else "water\tboil\nrolling",
    ]
    for query in nasty:
        for name in available_names():
            result = await get_strategy(name)(env.a, request(query, top_k=5))
            assert isinstance(result.chunks, list), (name, query)
    only_punct = await get_strategy("keyword")(env.a, request("!!! ???"))
    blank = await get_strategy("keyword")(env.a, request("   "))
    assert only_punct.chunks == [] and blank.chunks == []
    phrase = await get_strategy("keyword")(env.a, request('"salted water" rolling boil'))
    assert phrase.chunks and env.corpus.filename(phrase.chunks[0].chunk_id) == "cooking.txt"


async def case_projects_never_leak(env: ContractEnv) -> None:
    """Project B's chunks never appear in project A's results (and the reverse)."""
    a_ids, b_ids = env.corpus.ids(PROJECT_A), env.corpus.ids(PROJECT_B)
    backend_b = env.backend_for(PROJECT_B)
    for name in available_names():
        from_a = await get_strategy(name)(env.a, request(top_k=10, fetch_k=50))
        from_b = await get_strategy(name)(backend_b, request(top_k=10, fetch_k=50))
        assert from_a.chunks and from_b.chunks, name
        assert not set(_ids(from_a.chunks)) & b_ids, name
        assert set(_ids(from_b.chunks)) <= b_ids, name
    some_b = sorted(b_ids)[:3]
    assert await env.a.get_chunks(some_b) == []
    assert await env.a.neighbors(some_b[0], 3, 3) == []
    req = request(top_k=100, fetch_k=200)
    assert req.query_vector is not None
    everything = await env.a.vector_search(req.query_vector, 500)
    assert {c.chunk_id for c in everything} <= a_ids
    assert len(everything) == len([c for c in env.corpus.of(PROJECT_A) if c.vector is not None])


async def case_metadata_filters_apply_before_ranking(env: ContractEnv) -> None:
    """Filters narrow the candidates first, so up to top_k matching chunks still come back."""
    md_docs = {d.document_id for d in env.corpus.docs.values() if d.file_type == "md"}
    for name in ("semantic", "hybrid", "metadata_filter", "mmr", "parent_document"):
        filt = RetrievalFilters(file_type="md")
        result = await get_strategy(name)(env.a, request(top_k=5, filters=filt))
        assert len(result.chunks) == 5 or name == "parent_document", name
        assert result.chunks, name
        assert {c.document_id for c in result.chunks} <= md_docs, name
    # Keyword leg alone: these cooking words occur only in txt documents, so md gives nothing.
    none = await get_strategy("keyword")(
        env.a, request("pasta olive garlic", top_k=5, filters=RetrievalFilters(file_type="md"))
    )
    assert none.chunks == []

    lengths = sorted((len(c.text) for c in env.corpus.of(PROJECT_A) if c.vector), reverse=True)
    threshold = lengths[10]
    assert lengths[-1] < threshold  # the filter really removes some chunks
    sized = await get_strategy("metadata_filter")(
        env.a, request(top_k=5, filters=RetrievalFilters(min_chunk_size=threshold))
    )
    assert len(sized.chunks) == 5 and all(len(c.text) >= threshold for c in sized.chunks)

    topical = await get_strategy("metadata_filter")(
        env.a, request(top_k=5, filters=RetrievalFilters(metadata={"topic": "astronomy"}))
    )
    assert len(topical.chunks) == 5
    assert {c.metadata["topic"] for c in topical.chunks} == {"astronomy"}

    recent = await get_strategy("metadata_filter")(
        env.a, request(top_k=10, fetch_k=50, filters=RetrievalFilters(date_after="2024-01-01"))
    )
    assert recent.chunks and {c.metadata["topic"] for c in recent.chunks} <= {
        "cooking",
        "astronomy",
    }
    window = await get_strategy("metadata_filter")(
        env.a,
        request(
            top_k=10,
            filters=RetrievalFilters(date_after="2023-01-01", date_before="2023-12-31"),
        ),
    )
    assert window.chunks and {c.metadata["topic"] for c in window.chunks} == {"gardening"}

    cooking_doc = _uid(PROJECT_A, "cooking.txt")
    one_doc = await get_strategy("metadata_filter")(
        env.a, request(top_k=5, filters=RetrievalFilters(document_ids=(cooking_doc,)))
    )
    assert len(one_doc.chunks) == 5 and {c.document_id for c in one_doc.chunks} == {cooking_doc}


async def case_hybrid_is_the_weighted_sum_of_normalised_legs(env: ContractEnv) -> None:
    """score = alpha * normalised vector + (1 - alpha) * normalised keyword (F-RET-03)."""
    req = request("pasta water boil", top_k=5, alpha=0.7)
    assert req.query_vector is not None
    pool = 40
    vec = await env.a.vector_search(req.query_vector, pool)
    kw = await env.a.keyword_search(req.query, pool)
    vnorm = dict(zip(_ids(vec), normalise_minmax([c.score for c in vec]), strict=True))
    knorm = dict(zip(_ids(kw), normalise_minmax([c.score for c in kw]), strict=True))
    result = await get_strategy("hybrid")(env.a, req)
    assert result.status == "ok" and set(result.legs) == {"vector", "keyword"}
    for chunk in result.chunks:
        expected = 0.7 * vnorm.get(chunk.chunk_id, 0.0) + 0.3 * knorm.get(chunk.chunk_id, 0.0)
        assert math.isclose(chunk.score, expected, abs_tol=1e-9)
    assert [c.score for c in result.chunks] == sorted(
        (c.score for c in result.chunks), reverse=True
    )

    sem = await get_strategy("semantic")(env.a, request("pasta water boil", top_k=5))
    pure_vec = await get_strategy("hybrid")(env.a, request("pasta water boil", top_k=5, alpha=1.0))
    assert _ids(pure_vec.chunks) == _ids(sem.chunks)
    key = await get_strategy("keyword")(env.a, request("pasta water boil", top_k=5))
    pure_kw = await get_strategy("hybrid")(env.a, request("pasta water boil", top_k=5, alpha=0.0))
    assert _ids(pure_kw.chunks) == _ids(key.chunks)
    assert key.chunks and key.chunks[0].score == 1.0


async def case_mmr_selection(env: ContractEnv) -> None:
    """lambda 1 keeps similarity order, lambda 0 picks the least similar second, the pool is at
    least twice top_k, fewer chunks than top_k returns them all, a zero or empty vector does not
    fail (F-RET-04)."""
    req_args = {"top_k": 5, "fetch_k": 12}
    relevant = await get_strategy("mmr")(env.a, request(mmr_lambda=1.0, **req_args))  # type: ignore[arg-type]
    base = request()
    assert base.query_vector is not None
    pool = await env.a.vector_search(base.query_vector, 12)
    assert _ids(relevant.chunks) == _ids(pool[:5])
    assert all(
        math.isclose(c.score, p.score, abs_tol=1e-9)
        for c, p in zip(relevant.chunks, pool, strict=False)
    )

    diverse = await get_strategy("mmr")(env.a, request(mmr_lambda=0.0, **req_args))  # type: ignore[arg-type]
    first = next(c for c in env.corpus.chunks if c.chunk_id == diverse.chunks[0].chunk_id)
    assert diverse.chunks[0].chunk_id == pool[0].chunk_id
    by_id = {c.chunk_id: c for c in env.corpus.chunks}
    least_similar = min(
        pool[1:],
        key=lambda c: (
            float(_unit(by_id[c.chunk_id].vector) @ _unit(first.vector)),
            c.chunk_id.int,
        ),
    )
    assert diverse.chunks[1].chunk_id == least_similar.chunk_id

    widened = await get_strategy("mmr")(env.a, request(top_k=10, fetch_k=3))
    assert len(widened.chunks) == 10  # a small fetch_k does not cut the result short
    embedded = [c for c in env.corpus.chunks if c.project_id == PROJECT_A and c.vector is not None]
    few = await get_strategy("mmr")(env.a, request(top_k=100, fetch_k=3))
    assert len(few.chunks) == len(embedded) < 100
    zero = await get_strategy("mmr")(
        env.a, RetrievalRequest(query="x", query_vector=[0.0] * DIM, top_k=5)
    )
    assert zero.chunks == [] and zero.status == "degraded"
    empty = await get_strategy("mmr")(env.a, RetrievalRequest(query="x", query_vector=[], top_k=5))
    assert empty.chunks == [] and empty.status == "degraded"


async def case_parent_document_small_to_big(env: ContractEnv) -> None:
    """Hits are expanded to windows of neighbouring chunks; overlapping parents are merged."""
    req = request("telescope galaxies redshift", top_k=5, parent_size=300)
    assert req.query_vector is not None
    result = await get_strategy("parent_document")(env.a, req)
    children = {c.chunk_id: c for c in await env.a.vector_search(req.query_vector, 10)}
    assert result.chunks
    assert len({c.chunk_id for c in result.chunks}) == len(result.chunks)  # no parent repeated
    spans: dict[uuid.UUID, list[tuple[int, int]]] = {}
    grew = False
    for parent in result.chunks:
        doc = env.corpus.docs[parent.document_id]
        assert parent.text == doc.text[parent.start_char : parent.end_char]  # exact source slice
        hit = next(c for c in env.corpus.chunks if c.chunk_id == parent.chunk_id)
        grew = grew or len(parent.text) > len(hit.text)
        assert parent.end_char - parent.start_char <= max(300, len(hit.text))
        child_ids = parent.metadata["child_chunk_ids"]
        assert str(parent.chunk_id) in child_ids and set(map(uuid.UUID, child_ids)) <= set(children)
        assert math.isclose(parent.score, children[parent.chunk_id].score, abs_tol=1e-9)
        assert parent.score == max(children[uuid.UUID(i)].score for i in child_ids)
        for other in spans.get(parent.document_id, []):  # parents of a document never overlap
            assert parent.end_char <= other[0] or other[1] <= parent.start_char
        spans.setdefault(parent.document_id, []).append((parent.start_char, parent.end_char))
    assert grew
    scores = [c.score for c in result.chunks]
    assert scores == sorted(scores, reverse=True)
    assert {env.corpus.filename(c.chunk_id) for c in result.chunks[:1]} == {"astronomy.md"}

    whole = await get_strategy("parent_document")(
        env.a, request("telescope galaxies redshift", top_k=5, parent_size=2000)
    )
    astronomy = [c for c in whole.chunks if env.corpus.filename(c.chunk_id) == "astronomy.md"]
    assert len(astronomy) == 1  # every astronomy hit lies in the one merged parent
    assert astronomy[0].text == env.corpus.docs[astronomy[0].document_id].text


async def case_chunks_without_a_vector_are_excluded_from_vector_legs(env: ContractEnv) -> None:
    notes_id = _uid(PROJECT_A, "notes.txt", 0)
    req = request(NOTES_TEXT, top_k=50, fetch_k=50)
    for name in ("semantic", "mmr", "parent_document"):
        got = await get_strategy(name)(env.a, req)
        assert notes_id not in _ids(got.chunks), name
    kw = await get_strategy("keyword")(env.a, request("pasta boil water notes", top_k=20))
    assert notes_id in _ids(kw.chunks)  # it exists and is keyword-searchable


async def case_missing_embedding_is_reported_not_hidden(env: ContractEnv) -> None:
    """No query embedding: vector strategies return [] (degraded); hybrid falls back to the
    keyword leg and says so (F-RET-01 #2, F-RET-03)."""
    for name in ("semantic", "mmr", "parent_document"):
        got = await get_strategy(name)(env.a, RetrievalRequest(query=QUERY, query_vector=None))
        assert got.chunks == [] and got.status == "degraded" and got.notes, name
    got = await get_strategy("hybrid")(env.a, RetrievalRequest(query=QUERY, query_vector=None))
    assert got.chunks and got.status == "degraded" and got.legs == ("keyword",)
    assert any("embedding" in n for n in got.notes)
    kw = await get_strategy("keyword")(env.a, RetrievalRequest(query=QUERY, query_vector=None))
    assert kw.chunks and kw.status == "ok"


async def case_get_chunks_and_neighbors(env: ContractEnv) -> None:
    cooking = [
        c for c in env.corpus.of(PROJECT_A) if c.document_id == _uid(PROJECT_A, "cooking.txt")
    ]
    cooking.sort(key=lambda c: c.chunk_index)
    ids = [cooking[3].chunk_id, cooking[1].chunk_id, uuid.uuid4()]
    got = await env.a.get_chunks(ids)
    assert _ids(got) == ids[:2] and got[0].text == cooking[3].text and got[0].score == 0.0
    near = await env.a.neighbors(cooking[3].chunk_id, 2, 1)
    assert [c.chunk_id for c in near] == [
        cooking[1].chunk_id,
        cooking[2].chunk_id,
        cooking[4].chunk_id,
    ]
    first = await env.a.neighbors(cooking[0].chunk_id, 3, 2)
    assert [c.chunk_id for c in first] == [cooking[1].chunk_id, cooking[2].chunk_id]
    assert await env.a.neighbors(uuid.uuid4(), 1, 1) == []
    assert await env.a.get_chunks([]) == []


async def case_sentence_window_returns_the_best_sentence_with_its_window(env: ContractEnv) -> None:
    """The best-matching sentence plus `window` sentences each side, cut from the document;
    `score` is the sentence's similarity, not the chunk's (F-RET-06)."""
    cooking = SENTENCES["cooking.txt"]
    doc = env.corpus.docs[_uid(PROJECT_A, "cooking.txt")]
    strategy = get_strategy("sentence_window")

    exact = await strategy(env.a, request(cooking[0], top_k=3, window=0))
    top = exact.chunks[0]
    assert top.text == cooking[0] and top.metadata["best_sentence"] == cooking[0]
    assert top.metadata["sentence_index"] == 0 and top.metadata["window_source"] == "document"
    assert top.score == pytest.approx(1.0, abs=1e-6)  # the sentence is the query
    assert top.scores["chunk"] < top.score  # the chunk's own score is kept, not used

    query = "grate parmesan cheese hot plate basil leaves"
    got = await strategy(env.a, request(query, top_k=3, window=2))
    assert got.status == "ok" and got.legs == ("vector",)
    best = got.chunks[0]
    assert env.corpus.filename(best.chunk_id) == "cooking.txt"
    assert best.metadata["best_sentence"] == cooking[5] and best.metadata["sentence_index"] == 5
    assert best.text == " ".join(cooking[3:8])  # best sentence +- 2 sentences, from the document
    assert doc.text[best.start_char : best.end_char] == best.text
    assert best.metadata["window_sentences"] == 5
    windows: dict[uuid.UUID, list[tuple[int, int]]] = {}
    for chunk in got.chunks:  # overlapping windows of one document were merged
        for lo, hi in windows.get(chunk.document_id, []):
            assert chunk.end_char <= lo or hi <= chunk.start_char
        windows.setdefault(chunk.document_id, []).append((chunk.start_char, chunk.end_char))
    assert [c.score for c in got.chunks] == sorted((c.score for c in got.chunks), reverse=True)
    assert len(env.corpus.of(PROJECT_B)) > 0 and not (
        {c.chunk_id for c in got.chunks} & env.corpus.ids(PROJECT_B)
    )

    # An edge sentence has a shorter window (no sentences before the first one).
    first = await strategy(env.a, request(cooking[0], top_k=1, window=3))
    assert first.chunks[0].text == " ".join(cooking[0:4])


async def case_sentence_window_survives_an_embedding_failure(env: ContractEnv) -> None:
    """Embedding failure is reported, never fatal: hits keep their own text and score (bug fix)."""

    async def failing(texts: Sequence[str]) -> list[list[float]]:
        raise EmbedFailure("upstream_error")

    got = await get_strategy("sentence_window")(env.a, request(top_k=3, embed=failing))
    assert got.status == "degraded" and got.chunks and got.notes
    own = {c.chunk_id: c.text for c in env.corpus.chunks}
    assert all(c.text == own[c.chunk_id] for c in got.chunks)
    none = await get_strategy("sentence_window")(env.a, request(top_k=3, embed=None))
    assert none.status == "degraded" and none.chunks


async def case_ensemble_is_rrf_over_its_children(env: ContractEnv) -> None:
    """Reciprocal rank fusion, k 60, children run in turn, de-duplicated by chunk id (F-RET-11)."""
    from retrivex.retrieval.strategies import keyword, semantic

    req = request(top_k=5)
    pool = request(top_k=20)  # the ensemble asks each child for max(top_k, fetch_k)
    expected: dict[uuid.UUID, float] = {}
    for child in (semantic, keyword):
        for rank, chunk in enumerate((await child(env.a, pool)).chunks, start=1):
            expected[chunk.chunk_id] = expected.get(chunk.chunk_id, 0.0) + 1.0 / (60 + rank)
    order = sorted(expected, key=lambda cid: (-expected[cid], cid.int))[:5]
    got = await get_strategy("ensemble")(env.a, req)
    assert _ids(got.chunks) == order
    assert [c.score for c in got.chunks] == pytest.approx([expected[i] for i in order])
    assert len(set(_ids(got.chunks))) == len(got.chunks)
    assert {"rrf", "rank:semantic"} <= set(got.chunks[0].scores)
    assert got.status == "ok" and set(got.legs) == {"vector", "keyword"}

    other = await get_strategy("ensemble")(env.a, request(top_k=5, children=("hybrid", "mmr")))
    assert other.chunks and env.corpus.filename(other.chunks[0].chunk_id) == "cooking.txt"
    smaller_k = await get_strategy("ensemble")(env.a, request(top_k=5, rrf_k=1))
    assert smaller_k.chunks[0].score > got.chunks[0].score  # 1 / (1 + rank) is larger

    for bad, reason in (
        (("ensemble",), "invalid_ensemble_child"),
        (("hyde",), "invalid_ensemble_child"),
        (("contextual_compression",), "strategy_unavailable"),
        (("nope",), "strategy_unknown"),
    ):
        try:
            await get_strategy("ensemble")(env.a, request(children=bad))
        except RetrievalError as exc:
            assert exc.reason == reason, bad
        else:
            raise AssertionError(f"children {bad} must be rejected")

    degraded = await get_strategy("ensemble")(
        env.a, RetrievalRequest(query=QUERY, query_vector=None)
    )
    assert degraded.status == "degraded" and degraded.chunks  # the keyword child still answers


class _FailingLLM:
    provider = "openai_compat"
    default_model = "gpt-4o-mini"

    async def complete(self, *args: object, **kwargs: object) -> object:
        raise ProviderError("upstream", provider=self.provider, reason="http_500")


async def case_augmented_strategies(env: ContractEnv) -> None:
    """multi_query, hyde and query_expansion retrieve over the augmented queries; an LLM failure is
    reported and the original query is used (F-QRY-05, F-QRY-06, F-QRY-07)."""
    plain = await get_strategy("hybrid")(env.a, request(top_k=5))
    for name in ("multi_query", "hyde", "query_expansion"):
        got = await get_strategy(name)(env.a, request(top_k=5))
        assert got.status == "ok" and got.chunks, (name, got.notes)
        assert {c.stage for c in got.chunks} == {name}
        assert len(set(_ids(got.chunks))) == len(got.chunks) <= 5
        assert env.corpus.filename(got.chunks[0].chunk_id) == "cooking.txt", name
        try:
            await get_strategy(name)(env.a, request(top_k=5, augmenter=None))
        except RetrievalError as exc:
            assert exc.reason == "llm_required"
        else:
            raise AssertionError(f"{name} without an LLM must be refused")

    single = await get_strategy("multi_query")(env.a, request(top_k=5, variants=1))
    assert _ids(single.chunks) == _ids(plain.chunks)  # the original query alone

    failing = Augmenter(_FailingLLM(), cache=TTLCache())  # type: ignore[arg-type]
    for name in ("multi_query", "hyde", "query_expansion"):
        got = await get_strategy(name)(env.a, request(top_k=5, augmenter=failing))
        assert got.status == "degraded" and any("augmentation failed" in n for n in got.notes)
        assert _ids(got.chunks) == _ids(plain.chunks), name  # results from the original query

    try:
        await get_strategy("hyde")(env.a, request(top_k=5, base_method="multi_query"))
    except RetrievalError as exc:
        assert exc.reason == "invalid_base_method"
    else:
        raise AssertionError("an augmented strategy cannot wrap another one")

    async def failing_embed(texts: Sequence[str]) -> list[list[float]]:
        raise EmbedFailure("upstream_error")

    for name in ("multi_query", "hyde", "query_expansion"):
        got = await get_strategy(name)(env.a, request(top_k=5, embed=failing_embed))
        assert got.status == "degraded" and got.chunks and got.notes, name


async def case_a_day_as_a_date_bound_covers_the_whole_day(env: ContractEnv) -> None:
    """Both backends read the bounds alike (review A10-8). Astronomy is dated 2024-03-01."""

    async def topics(**bounds: str) -> set[str]:
        filters = RetrievalFilters(**bounds)  # type: ignore[arg-type]
        result = await get_strategy("semantic")(env.a, request(top_k=50, filters=filters))
        return {c.metadata["topic"] for c in result.chunks}

    day = "2024-03-01"
    assert await topics(date_after=day, date_before=day) == {"astronomy"}
    # a date-time with a zone is compared in UTC: this is 2024-02-29T23:00:00Z
    assert "astronomy" not in await topics(date_before="2024-03-01T01:00:00+02:00")
    assert "astronomy" in await topics(date_before="2024-03-01T01:00:00Z")


CASES: list[Callable[[ContractEnv], Awaitable[None]]] = [
    case_every_available_strategy_ranks_results,
    case_semantic_matches_brute_force_cosine,
    case_unknown_vector_dimension_is_rejected,
    case_punctuation_and_quotes_do_not_error,
    case_projects_never_leak,
    case_metadata_filters_apply_before_ranking,
    case_hybrid_is_the_weighted_sum_of_normalised_legs,
    case_mmr_selection,
    case_parent_document_small_to_big,
    case_chunks_without_a_vector_are_excluded_from_vector_legs,
    case_missing_embedding_is_reported_not_hidden,
    case_get_chunks_and_neighbors,
    case_sentence_window_returns_the_best_sentence_with_its_window,
    case_sentence_window_survives_an_embedding_failure,
    case_ensemble_is_rrf_over_its_children,
    case_augmented_strategies,
    case_a_day_as_a_date_bound_covers_the_whole_day,
]
