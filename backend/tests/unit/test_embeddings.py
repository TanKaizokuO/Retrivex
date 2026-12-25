"""Embedders, the factory and the catalogue. No network: HTTP is mocked with respx."""

# covers: F-EMB-01, F-EMB-02, F-EMB-03, F-EMB-04, F-EMB-06, X-OFF-01

import asyncio
import math
import sys
import types
from typing import Any

import httpx
import pytest
import respx

from retrivex.config import Settings
from retrivex.providers.embeddings import catalogue, local
from retrivex.providers.embeddings.base import Embedder, batched, get_embedder
from retrivex.providers.embeddings.catalogue import MODEL_SPECS, UNSUPPORTED_MODELS, find_spec
from retrivex.providers.embeddings.hash import (
    SLICE_CHARS,
    HashEmbedder,
    hash_embed,
    stem,
    tokenize,
)
from retrivex.providers.embeddings.hosted import (
    COHERE_EMBED_URL,
    OPENAI_EMBEDDINGS_URL,
    CohereEmbedder,
    OpenAIEmbedder,
)
from retrivex.providers.errors import (
    REASON_MISSING_KEY,
    REASON_NOT_INSTALLED,
    REASON_UNKNOWN_MODEL,
    REASON_UNSUPPORTED,
    ProviderError,
    ProviderUnavailable,
)


@pytest.fixture(autouse=True)
def _no_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "OPENAI_API_KEY",
        "COHERE_API_KEY",
        "RETRIVEX_OPENAI_API_KEY",
        "RETRIVEX_COHERE_API_KEY",
        "RETRIVEX_LLM_BASE_URL",
        "RETRIVEX_LLM_API_KEY",
        "RETRIVEX_LLM_PROVIDER",
    ):
        monkeypatch.delenv(name, raising=False)


def settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def norm(v: list[float]) -> float:
    return math.sqrt(sum(x * x for x in v))


class Sleeps:
    """Records backoff waits instead of sleeping."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


# ---------------------------------------------------------------- hash embedder


async def test_hash_embeddings_are_deterministic_and_unit_norm() -> None:
    emb = HashEmbedder("retrivex-hash-384", 384)
    texts = ["The quick brown fox", "", "!!! ???", "naïve café résumé", "word " * 500]
    first = await emb.embed_documents(texts)
    second = await emb.embed_documents(texts)
    assert first == second
    for vec in first:
        assert len(vec) == 384
        assert norm(vec) == pytest.approx(1.0, abs=1e-9)
    assert await emb.embed_query("The quick brown fox") == first[0]


def test_hash_embedding_golden_value_is_stable_across_machines() -> None:
    # blake2b is specified, so these buckets must never change (stored vectors depend on it).
    vec = hash_embed("retrieval augmented generation", 384)
    nonzero = {i: round(x, 6) for i, x in enumerate(vec) if x}
    assert nonzero == {
        118: 0.534522,
        160: 0.534522,
        205: -0.267261,
        351: -0.534522,
        354: -0.267261,
    }


@pytest.mark.parametrize(
    ("anchor", "related", "unrelated"),
    [
        (
            "How do I reset my account password?",
            "Steps to reset a forgotten account password",
            "The mitochondria is the powerhouse of the cell",
        ),
        (
            "chunk size and overlap for retrieval",
            "Choosing the chunk overlap and size for document retrieval",
            "Quarterly revenue grew in the northern region",
        ),
        (
            "kubernetes pods restart loop",
            "Pods in a restart loop on the kubernetes cluster",
            "Recipe for sourdough bread with rye flour",
        ),
    ],
)
def test_related_text_scores_higher_than_unrelated(
    anchor: str, related: str, unrelated: str
) -> None:
    a, r, u = (hash_embed(t, 384) for t in (anchor, related, unrelated))
    assert cos(a, r) > cos(a, u)
    assert cos(a, r) > 0.2


def test_hash_dimensions_and_tokenizer() -> None:
    assert len(hash_embed("hello", 768)) == 768
    assert hash_embed("hello", 384) != hash_embed("hello world", 384)
    assert stem("running") == "runn"
    assert stem("class") == "class"
    assert stem("is") == "is"
    assert tokenize("Cats, DOGS!") == ["cat", "dog"]


async def test_hash_embedder_metadata() -> None:
    emb = get_embedder("retrivex-hash-768")
    assert isinstance(emb, Embedder)
    assert (emb.model_id, emb.dim, emb.provider, emb.price_per_million_tokens) == (
        "retrivex-hash-768",
        768,
        "retrivex",
        0.0,
    )


def test_batched_helper() -> None:
    assert [list(b) for b in batched([1, 2, 3, 4, 5], 2)] == [[1, 2], [3, 4], [5]]
    with pytest.raises(ValueError, match="positive"):
        list(batched([1], 0))


# ---------------------------------------------------------------- factory


def test_factory_default_model_is_offline_hash() -> None:
    assert get_embedder(settings().default_embedding_model).model_id == "retrivex-hash-384"


def test_factory_unknown_model_names_the_model() -> None:
    with pytest.raises(ProviderUnavailable) as err:
        get_embedder("nope-9000")
    assert err.value.reason == REASON_UNKNOWN_MODEL
    assert "nope-9000" in err.value.message


def test_factory_rejects_unsupported_providers_clearly() -> None:
    for model_id, provider in UNSUPPORTED_MODELS.items():
        with pytest.raises(ProviderUnavailable) as err:
            get_embedder(model_id)
        assert err.value.reason == REASON_UNSUPPORTED
        assert provider in err.value.message


def test_factory_missing_key_has_no_fallback() -> None:
    cfg = settings()
    with pytest.raises(ProviderUnavailable) as err:
        get_embedder("text-embedding-3-small", cfg)
    assert err.value.reason == REASON_MISSING_KEY
    assert err.value.status_code == 503
    assert err.value.details == {"reason": REASON_MISSING_KEY, "model": "text-embedding-3-small"}
    with pytest.raises(ProviderUnavailable) as err2:
        get_embedder("embed-english-v3.0", cfg)
    assert "COHERE_API_KEY" in err2.value.message


def test_factory_builds_hosted_embedders_when_keys_are_set() -> None:
    cfg = settings(openai_api_key="sk-test", cohere_api_key="co-test")
    openai_emb = get_embedder("text-embedding-3-large", cfg)
    assert (openai_emb.provider, openai_emb.dim, openai_emb.price_per_million_tokens) == (
        "openai",
        3072,
        0.13,
    )
    assert get_embedder("embed-v4", cfg).model_id == "embed-v4.0"  # alias


def test_factory_local_needs_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local, "sentence_transformers_installed", lambda: False)
    with pytest.raises(ProviderUnavailable) as err:
        get_embedder("all-MiniLM-L6-v2")
    assert err.value.reason == REASON_NOT_INSTALLED


# ---------------------------------------------------------------- OpenAI (respx)


def openai_embedder(**kwargs: Any) -> OpenAIEmbedder:
    spec = find_spec("text-embedding-3-small")
    assert spec is not None
    kwargs.setdefault("sleep", Sleeps())
    return OpenAIEmbedder(spec, api_key="sk-secret-key", **kwargs)


def openai_reply(count: int, dim: int = 1536, *, reverse: bool = False) -> dict[str, Any]:
    rows = [{"index": i, "embedding": [float(i)] * dim} for i in range(count)]
    return {"data": list(reversed(rows)) if reverse else rows}


@respx.mock
async def test_openai_request_shape_and_result_order() -> None:
    route = respx.post(OPENAI_EMBEDDINGS_URL).respond(json=openai_reply(3, reverse=True))
    vectors = await openai_embedder().embed_documents(["a", "b", "c"])
    assert [v[0] for v in vectors] == [0.0, 1.0, 2.0]
    assert all(len(v) == 1536 for v in vectors)
    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer sk-secret-key"
    assert request.content and b'"model":"text-embedding-3-small"' in request.content
    assert b'"input":["a","b","c"]' in request.content


@respx.mock
async def test_openai_batches_200_texts_within_the_cap() -> None:
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        count = len(json.loads(request.content)["input"])
        sizes.append(count)
        return httpx.Response(200, json=openai_reply(count))

    respx.post(OPENAI_EMBEDDINGS_URL).mock(side_effect=handler)
    vectors = await openai_embedder(batch_size=64).embed_documents([f"t{i}" for i in range(200)])
    assert len(vectors) == 200
    assert sizes == [64, 64, 64, 8]


@respx.mock
async def test_openai_retries_on_429_then_succeeds() -> None:
    sleeps = Sleeps()
    route = respx.post(OPENAI_EMBEDDINGS_URL).mock(
        side_effect=[
            httpx.Response(429, json={"error": {"message": "slow down"}}),
            httpx.Response(503),
            httpx.Response(200, json=openai_reply(1)),
        ]
    )
    vector = await openai_embedder(sleep=sleeps, backoff=0.5).embed_query("hello")
    assert len(vector) == 1536
    assert route.call_count == 3
    assert sleeps.calls == [0.5, 1.0]  # exponential backoff


@respx.mock
async def test_openai_gives_up_after_three_retries_and_names_the_batch() -> None:
    route = respx.post(OPENAI_EMBEDDINGS_URL).respond(429, json={"error": {"message": "limit"}})
    with pytest.raises(ProviderError) as err:
        await openai_embedder(batch_size=1).embed_documents(["a", "b"])
    assert route.call_count == 4  # first try + 3 retries, all on batch 0
    assert err.value.batch_index == 0
    assert err.value.reason == "rate_limited"
    assert err.value.upstream_status == 429
    assert "sk-secret-key" not in err.value.message


@respx.mock
async def test_openai_second_batch_failure_reports_index_1() -> None:
    respx.post(OPENAI_EMBEDDINGS_URL).mock(
        side_effect=[httpx.Response(200, json=openai_reply(1)), httpx.Response(400)]
    )
    with pytest.raises(ProviderError) as err:
        await openai_embedder(batch_size=1).embed_documents(["a", "b"])
    assert err.value.batch_index == 1
    assert err.value.details["batch_index"] == 1


@respx.mock
async def test_openai_client_error_is_not_retried() -> None:
    route = respx.post(OPENAI_EMBEDDINGS_URL).respond(401, json={"error": {"message": "bad key"}})
    with pytest.raises(ProviderError) as err:
        await openai_embedder().embed_query("x")
    assert route.call_count == 1
    assert "HTTP 401" in err.value.message
    assert "bad key" not in err.value.message  # the provider's own text is never shown


@respx.mock
async def test_openai_timeout_is_retried_and_reported() -> None:
    route = respx.post(OPENAI_EMBEDDINGS_URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ProviderError) as err:
        await openai_embedder(retries=2).embed_query("x")
    assert route.call_count == 3
    assert err.value.reason == "timeout"


@respx.mock
async def test_openai_wrong_dimension_is_an_error() -> None:
    respx.post(OPENAI_EMBEDDINGS_URL).respond(json=openai_reply(1, dim=10))
    with pytest.raises(ProviderError, match="dimension"):
        await openai_embedder().embed_query("x")


# ---------------------------------------------------------------- Cohere (respx)


def cohere_embedder(model: str = "embed-english-v3.0", **kwargs: Any) -> CohereEmbedder:
    spec = find_spec(model)
    assert spec is not None
    kwargs.setdefault("sleep", Sleeps())
    return CohereEmbedder(spec, api_key="co-secret", **kwargs)


def cohere_reply(count: int, dim: int = 1024) -> dict[str, Any]:
    return {"embeddings": {"float": [[0.5] * dim for _ in range(count)]}}


@respx.mock
async def test_cohere_uses_document_type_for_documents_and_query_type_for_queries() -> None:
    import json

    route = respx.post(COHERE_EMBED_URL).mock(
        side_effect=[
            httpx.Response(200, json=cohere_reply(2)),
            httpx.Response(200, json=cohere_reply(1)),
        ]
    )
    emb = cohere_embedder()
    docs = await emb.embed_documents(["a", "b"])
    query = await emb.embed_query("a question")
    assert len(docs) == 2
    assert len(query) == 1024
    doc_body = json.loads(route.calls[0].request.content)
    query_body = json.loads(route.calls[1].request.content)
    assert doc_body["input_type"] == "search_document"
    assert query_body["input_type"] == "search_query"
    assert query_body["texts"] == ["a question"]
    assert query_body["embedding_types"] == ["float"]
    assert route.calls[0].request.headers["authorization"] == "Bearer co-secret"


@respx.mock
async def test_cohere_v4_requests_1024_dimensions() -> None:
    import json

    route = respx.post(COHERE_EMBED_URL).respond(json=cohere_reply(1))
    await cohere_embedder("embed-v4.0").embed_query("q")
    assert json.loads(route.calls[0].request.content)["output_dimension"] == 1024


@respx.mock
async def test_cohere_batches_to_96_and_retries_429() -> None:
    import json

    sizes: list[int] = []
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "2"})
        count = len(json.loads(request.content)["texts"])
        sizes.append(count)
        return httpx.Response(200, json=cohere_reply(count))

    respx.post(COHERE_EMBED_URL).mock(side_effect=handler)
    sleeps = Sleeps()
    vectors = await cohere_embedder(sleep=sleeps).embed_documents([f"t{i}" for i in range(200)])
    assert len(vectors) == 200
    assert sizes == [96, 96, 8]
    assert sleeps.calls == [2.0]  # Retry-After honoured


@respx.mock
async def test_cohere_bad_shape_is_an_error() -> None:
    respx.post(COHERE_EMBED_URL).respond(json={"embeddings": []})
    with pytest.raises(ProviderError, match=r"embeddings\.float"):
        await cohere_embedder().embed_query("x")


# ---------------------------------------------------------------- local


def install_fake_sentence_transformers(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    loads: list[str] = []

    class FakeModel:
        def __init__(self, name: str) -> None:
            loads.append(name)

        def encode(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
            assert kwargs["normalize_embeddings"] is True
            return [[1.0] + [0.0] * 383 for _ in texts]

    module = types.ModuleType("sentence_transformers")
    module.SentenceTransformer = FakeModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    monkeypatch.setattr(local, "sentence_transformers_installed", lambda: True)
    monkeypatch.setattr(local, "_MODELS", {})
    return loads


async def test_local_model_is_loaded_once_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    loads = install_fake_sentence_transformers(monkeypatch)
    emb = get_embedder("all-MiniLM-L6-v2")
    first = await emb.embed_documents(["a", "b"])
    await emb.embed_query("c")
    await get_embedder("all-MiniLM-L6-v2").embed_documents(["d"])
    assert loads == ["all-MiniLM-L6-v2"]
    assert (len(first), len(first[0]), emb.dim, emb.price_per_million_tokens) == (2, 384, 384, 0.0)


async def test_local_empty_input_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_sentence_transformers(monkeypatch)
    assert await get_embedder("BAAI/bge-small-en-v1.5").embed_documents([]) == []


async def test_local_query_gets_the_model_cards_instruction_and_passages_do_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    async def record(self: local.LocalEmbedder, texts: list[str]) -> list[list[float]]:
        seen.extend(texts)
        return [[0.0] for _ in texts]

    install_fake_sentence_transformers(monkeypatch)
    monkeypatch.setattr(local.LocalEmbedder, "embed_documents", record)
    bge = get_embedder("BAAI/bge-small-en-v1.5")
    await bge.embed_documents(["a passage"])
    await bge.embed_query("a question")
    await get_embedder("all-MiniLM-L6-v2").embed_query("a question")
    assert seen == [
        "a passage",
        "Represent this sentence for searching relevant passages: a question",
        "a question",
    ]


class _WordTokenizer:
    """One token per word plus the two special tokens a real tokenizer adds."""

    def __call__(self, texts: list[str], **kwargs: Any) -> dict[str, list[list[int]]]:
        assert kwargs["truncation"] is False  # a truncating count would never find anything
        return {"input_ids": [[0] * (len(t.split()) + 2) for t in texts]}


async def test_a_local_model_counts_the_texts_it_would_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review A2-6: a text over `max_seq_length` is embedded from its start only."""
    monkeypatch.setattr(local, "sentence_transformers_installed", lambda: True)
    model = types.SimpleNamespace(max_seq_length=10, tokenizer=_WordTokenizer())
    monkeypatch.setattr(local, "_MODELS", {"sentence-transformers/all-MiniLM-L6-v2": model})
    monkeypatch.setattr(local, "_COUNTERS", {})
    emb = local.LocalEmbedder(find_spec("all-MiniLM-L6-v2"))  # type: ignore[arg-type]
    monkeypatch.setattr(emb, "_name", "sentence-transformers/all-MiniLM-L6-v2")
    texts = ["short", "w " * 8, "w " * 9]  # 3, 10 and 11 tokens
    assert await emb.count_truncated(texts) == 1
    assert await emb.count_truncated([]) == 0


@pytest.mark.local_models
async def test_real_local_model_has_384_dims() -> None:
    emb = get_embedder("all-MiniLM-L6-v2")
    vec = await emb.embed_query("hello")
    assert len(vec) == 384


# ---------------------------------------------------------------- catalogue


def test_catalogue_lists_only_instantiable_models() -> None:
    cfg = settings(openai_api_key="sk", cohere_api_key="co")
    entries = catalogue.list_catalogue(cfg)
    assert {e["id"] for e in entries} == {s.id for s in MODEL_SPECS}
    for entry in entries:
        assert entry["id"] not in UNSUPPORTED_MODELS
        assert entry["instantiable"] is True
        if entry["provider"] != "local":
            assert get_embedder(entry["id"], cfg).dim == entry["dimensions"]


def test_catalogue_entries_have_required_fields() -> None:
    required = {
        "id", "provider", "name", "dimensions", "max_tokens", "cost_per_million_tokens",
        "quality_tier", "speed_tier", "best_for", "supports_matryoshka", "self_hostable",
        "notes", "requires_key", "available", "price_verified", "price_as_of",
    }  # fmt: skip
    for entry in catalogue.list_catalogue(settings()):
        assert required <= entry.keys()
        assert entry["dimensions"] > 0
        assert entry["max_tokens"] > 0
        assert entry["quality_tier"] in {"baseline", "standard", "premium"}
        assert entry["price_verified"] is False


def test_catalogue_no_cost_means_self_hostable() -> None:
    for spec in MODEL_SPECS:
        assert (spec.cost_per_million_tokens is None) == spec.self_hostable


def test_catalogue_availability_follows_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local, "sentence_transformers_installed", lambda: False)
    monkeypatch.setattr(catalogue, "sentence_transformers_installed", lambda: False)
    by_id = {e["id"]: e for e in catalogue.list_catalogue(settings())}
    assert by_id["retrivex-hash-384"]["available"] is True
    assert by_id["text-embedding-3-small"]["available"] is False
    assert by_id["text-embedding-3-small"]["requires_key"] is True
    assert "OPENAI_API_KEY" in by_id["text-embedding-3-small"]["unavailable_reason"]
    assert by_id["all-MiniLM-L6-v2"]["available"] is False
    by_id = {e["id"]: e for e in catalogue.list_catalogue(settings(openai_api_key="sk"))}
    assert by_id["text-embedding-3-small"]["available"] is False  # a key alone enables nothing
    listed = settings(openai_api_key="sk", allowed_embedding_models=["text-embedding-3-small"])
    by_id = {e["id"]: e for e in catalogue.list_catalogue(listed)}
    assert by_id["text-embedding-3-small"]["available"] is True
    assert by_id["embed-v4.0"]["available"] is False


def test_hosted_models_are_available_only_when_the_operator_enabled_them() -> None:
    keys = {"openai_api_key": "sk", "cohere_api_key": "co"}
    by_id = {e["id"]: e for e in catalogue.list_catalogue(settings(**keys))}
    for model_id in ("text-embedding-3-small", "embed-v4.0"):
        assert by_id[model_id]["available"] is False
        assert by_id[model_id]["unavailable_reason"] == catalogue.NOT_LISTED_REASON
    assert by_id["retrivex-hash-768"]["available"] is True  # free models need no listing

    cfg = settings(
        **keys,
        default_embedding_model="text-embedding-3-small",
        allowed_embedding_models=["embed-v4"],  # an alias
    )
    by_id = {e["id"]: e for e in catalogue.list_catalogue(cfg)}
    assert by_id["text-embedding-3-small"]["available"] is True
    assert by_id["embed-v4.0"]["available"] is True
    assert by_id["embed-v4.0"]["unavailable_reason"] is None
    assert by_id["text-embedding-3-large"]["available"] is False

    keyless = {e["id"]: e for e in catalogue.list_catalogue(settings())}
    reason = keyless["text-embedding-3-large"]["unavailable_reason"]
    assert reason == "OPENAI_API_KEY is not set"  # the missing key is named first


def test_catalogue_matches_spec_b3_for_shared_models() -> None:
    expected = {
        "text-embedding-3-small": (1536, 8191, 0.02),
        "text-embedding-3-large": (3072, 8191, 0.13),
        "embed-v4.0": (1024, 128000, 0.10),
        "all-MiniLM-L6-v2": (384, 256, None),
    }
    for model_id, (dim, max_tokens, cost) in expected.items():
        spec = find_spec(model_id)
        assert spec is not None
        assert (spec.dimensions, spec.max_tokens, spec.cost_per_million_tokens) == (
            dim,
            max_tokens,
            cost,
        )


async def test_hashing_a_large_batch_lets_the_loop_turn_and_changes_no_vector() -> None:
    texts = [f"chunk {i} " + "alpha beta gamma delta " * 300 for i in range(40)]
    turns = 0

    async def ticker() -> None:
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0)

    task = asyncio.create_task(ticker())
    vectors = await HashEmbedder("retrivex-hash-384", 384).embed_documents(texts)
    task.cancel()
    assert vectors == [hash_embed(text, 384) for text in texts]
    assert turns >= sum(map(len, texts)) // SLICE_CHARS - 1
