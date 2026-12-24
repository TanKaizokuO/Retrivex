"""POST /rerank and GET /rerank/methods on the real app (auth, rate limit, error envelope).

covers: F-RRK-01, F-RRK-02, F-RRK-03, F-RRK-05, F-RRK-06, F-RRK-07, F-RRK-08, F-RRK-10, F-RRK-11,
F-RRK-12, F-RRK-13, X-RL-01
"""

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from retrivex.config import Settings
from retrivex.main import create_app
from retrivex.providers.embeddings.local import sentence_transformers_installed
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLMResult, Usage

URL = "/api/v1/rerank"
QUERY = "boil pasta salted water"
DOCS = [
    {"id": "tomato", "text": "Tomato seedlings need sunlight and regular watering in spring."},
    {"id": "space", "text": "Telescopes gather light from distant galaxies."},
    {
        "id": "pasta",
        "text": "Bring a large pot of salted water to a rolling boil and add the pasta.",
        "metadata": {"title": "Cooking", "source": "cook.md"},
    },
    {"id": "compost", "text": "Compost improves soil.", "metadata": None},
]


async def rerank(client: httpx.AsyncClient, headers: dict[str, str], **body: Any) -> httpx.Response:
    payload = {"query": QUERY, "documents": DOCS, **body}
    return await client.post(URL, json=payload, headers=headers)


@pytest.fixture
async def headers(signup) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return await signup()


async def test_requires_authentication(client: httpx.AsyncClient) -> None:
    assert (await client.post(URL, json={"query": "q", "documents": []})).status_code == 401
    assert (await client.get(f"{URL}/methods")).status_code == 401


async def test_methods_list(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    body = (await client.get(f"{URL}/methods", headers=headers)).json()
    assert body["default_method"] == "bm25"
    by_name = {m["name"]: m for m in body["methods"]}
    assert by_name["bm25"]["status"] == "available"
    assert by_name["flashrank"]["implementation"] == "bm25"
    assert by_name["cohere"]["status"] == "deferred"
    expected = "available" if sentence_transformers_installed() else "unavailable"
    assert by_name["cross_encoder"]["status"] == by_name["bge"]["status"] == expected
    assert by_name["cross_encoder"]["default_model"] == "cross-encoder/ms-marco-MiniLM-L-12-v2"


@pytest.mark.parametrize(
    "method",
    [
        "bm25",
        "flashrank",
        "contextual",
        "llm_pointwise",
        "llm_listwise",
        "cascade",
        "llm",
        "listwise-llm",
    ],
)
async def test_every_available_method_puts_the_relevant_document_first(
    client: httpx.AsyncClient, headers: dict[str, str], method: str
) -> None:
    resp = await rerank(client, headers, method=method, top_k=3)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["results"][0]["id"] == "pasta", method
    assert len(body["results"]) == 3
    assert [r["rank"] for r in body["results"]] == [1, 2, 3]
    assert body["status"] == "ok" and body["provider"]
    assert body["results"][0]["text"] == DOCS[2]["text"]
    assert body["results"][0]["index"] == 2 and body["results"][0]["scored"] is True


async def test_providers_are_recorded(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    llm = (await rerank(client, headers, method="llm_pointwise")).json()
    assert llm["provider"] == "fake" and llm["score_kind"] == "llm_grade"
    assert llm["usage"]["calls"] == 4
    lexical = (await rerank(client, headers, method="bm25")).json()
    assert lexical["provider"] == "retrivex" and lexical["usage"]["calls"] == 0
    flash = (await rerank(client, headers, method="flashrank")).json()
    assert flash["method"] == "flashrank" and flash["implementation"] == "bm25" and flash["notes"]


async def test_rank_methods(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    rrf = (await rerank(client, headers, method="rrf", parameters={"k": 60})).json()
    assert [r["id"] for r in rrf["results"]] == ["tomato", "space", "pasta", "compost"][:5]
    assert rrf["results"][0]["score"] == pytest.approx(1 / 61)
    div = (
        await rerank(client, headers, method="diversity", parameters={"lambda_param": 1.0})
    ).json()
    assert div["results"][0]["id"] == "pasta" and div["provider"] == "retrivex"
    lim = (
        await rerank(
            client,
            headers,
            method="lost_in_middle",
            top_k=4,
            parameters={"pre_reranker": {"method": "bm25"}},
        )
    ).json()
    assert lim["results"][0]["id"] == "pasta"


async def test_no_reranker_is_not_a_method(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await rerank(client, headers, method="none")
    assert resp.status_code == 400
    assert resp.json()["error"]["details"]["reason"] == "unknown_method"


async def test_unknown_method_is_400(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    resp = await rerank(client, headers, method="magic")
    assert resp.status_code == 400
    assert resp.json()["error"]["details"]["reason"] == "unknown_method"


async def test_parameter_keys_that_collide_are_400(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    for key in ("provider", "model"):
        resp = await rerank(client, headers, method="bm25", parameters={key: "x"})
        assert resp.status_code == 400, resp.text
        assert resp.json()["error"]["details"]["reason"] == "invalid_parameters"
    assert (await rerank(client, headers, method="rrf", parameters={"zz": 1})).status_code == 400


async def test_documents_without_text_are_400(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await client.post(
        URL,
        json={"query": "q", "documents": [{"text": "ok"}, {"id": "x"}, {"text": "  "}]},
        headers=headers,
    )
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["details"]["reason"] == "document_text_missing"
    assert error["details"]["indexes"] == [1, 2]


async def test_lambda_outside_zero_one_is_400(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await rerank(client, headers, method="diversity", parameters={"lambda_param": 1.5})
    assert resp.status_code == 400


async def test_top_k_is_validated(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    assert (await rerank(client, headers, top_k=0)).status_code == 422
    assert (await rerank(client, headers, top_k=101)).status_code == 422


async def test_empty_documents_return_empty_results(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await client.post(
        URL, json={"query": "q", "documents": [], "method": "bm25"}, headers=headers
    )
    assert resp.status_code == 200 and resp.json()["results"] == []


@pytest.mark.skipif(sentence_transformers_installed(), reason="the local extra is installed")
@pytest.mark.parametrize("method", ["cross_encoder", "cross-encoder", "bge"])
async def test_cross_encoder_without_the_extra_is_400(
    client: httpx.AsyncClient, headers: dict[str, str], method: str
) -> None:
    resp = await rerank(client, headers, method=method)
    assert resp.status_code == 400, resp.text
    details = resp.json()["error"]["details"]
    assert details["reason"] == "reranker_unavailable" and details["cause"] == "not_installed"


async def test_deferred_method_is_400_unavailable(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await rerank(client, headers, method="cohere")
    assert resp.status_code == 400
    assert resp.json()["error"]["details"]["reason"] == "reranker_unavailable"


class FlakyLLM:
    """Fails for the document that mentions salted water; grades the others 3."""

    provider = "flaky"
    default_model = "flaky-1"

    def __init__(self, fail_all: bool = False) -> None:
        self.fail_all = fail_all

    async def complete(self, messages: Any, **kwargs: Any) -> LLMResult:
        document = messages[-1].content.partition("Document:\n")[2]
        if self.fail_all or "salted" in document:
            raise ProviderError("down", provider="flaky", reason="upstream_error")
        return LLMResult("3", "flaky", "flaky-1", Usage(5, 1), None, 1.0)


async def test_pointwise_with_a_failing_llm_is_partial(
    app: FastAPI, client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    app.state.llm = FlakyLLM()
    resp = await rerank(client, headers, method="llm_pointwise", top_k=4)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "partial" and body["error"]
    assert body["provider"] == "flaky"
    last = body["results"][-1]
    assert last["id"] == "pasta" and last["scored"] is False and last["score"] is None
    assert all(r["scored"] and r["score"] == 3.0 for r in body["results"][:-1])


async def test_every_call_failing_is_502_reranker_failed(
    app: FastAPI, client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    app.state.llm = FlakyLLM(fail_all=True)
    resp = await rerank(client, headers, method="llm_pointwise")
    assert resp.status_code == 502
    assert resp.json()["error"]["details"]["reason"] == "reranker_failed"
    # a cascade whose second stage fails is a labelled partial result, not an error
    resp = await rerank(client, headers, method="cascade")
    body = resp.json()
    assert resp.status_code == 200 and body["status"] == "partial"
    assert [s["status"] for s in body["stages"]] == ["ok", "skipped"]


async def test_rerank_is_rate_limited(database_url: str, tmp_path: Path) -> None:
    app = create_app(
        Settings(
            database_url=database_url,
            environment="test",
            upload_dir=str(tmp_path / "u"),
            rate_limit_per_minute=2,
        )
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        reg = {"email": "r@example.com", "password": "password-123"}
        await client.post("/api/v1/auth/register", json=reg)
        token = (await client.post("/api/v1/auth/login", json=reg)).json()["access_token"]
        client.cookies.clear()
        h = {"Authorization": f"Bearer {token}"}
        codes = [(await rerank(client, h)).status_code for _ in range(3)]
        assert codes == [200, 200, 429]
    await app.state.engine.dispose()


_BS = "\\"  # the JSON escape of a lone surrogate, as a client would send it
_LONE = f"{_BS}ud800"
_DEEP = "[" * 3000 + "]" * 3000


@pytest.mark.parametrize(
    ("document", "method"),
    [
        (f'{{"text": "a", "metadata": {{"k": "{_LONE}"}}}}', "bm25"),
        (f'{{"text": "a", "metadata": {{"k": [{{"{_LONE}": 1}}]}}}}', "bm25"),
        (f'{{"text": "a {_LONE}"}}', "bm25"),
        (f'{{"text": "a {_LONE}"}}', "llm_listwise"),
        (f'{{"text": "a", "metadata": {{"k": {_DEEP}}}}}', "bm25"),
    ],
    ids=["metadata-value", "metadata-key", "text", "text-to-a-model", "nested-too-deeply"],
)
async def test_a_document_that_cannot_be_sent_back_is_422(
    client: httpx.AsyncClient, headers: dict[str, str], document: str, method: str
) -> None:
    body = f'{{"query": "a", "method": "{method}", "documents": [{{"text": "b"}}, {document}]}}'
    resp = await client.post(
        URL, content=body.encode(), headers={**headers, "content-type": "application/json"}
    )
    assert resp.status_code == 422, resp.text
    (error,) = resp.json()["error"]["details"]["errors"]
    assert error["loc"] == ["body", "documents", 1]


async def test_ordinary_nested_metadata_is_sent_back(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    metadata = {"tags": ["naïve", "😀"], "a": {"b": {"c": [1, None, True]}}}
    resp = await rerank(client, headers, documents=[{"text": "pasta", "metadata": metadata}])
    assert resp.status_code == 200, resp.text
    assert resp.json()["results"][0]["metadata"] == metadata
