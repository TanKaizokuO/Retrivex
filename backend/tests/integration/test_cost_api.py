"""Cost endpoints on the real app (auth, error envelope, 422 for unknown models).

covers: F-CST-01, F-CST-02, F-CST-03, F-CST-04
"""

import httpx
import pytest
from fastapi import FastAPI

C = "/api/v1/cost"


@pytest.fixture
async def headers(signup) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return await signup()


async def test_pricing_is_public_dated_and_unverified(client: httpx.AsyncClient) -> None:
    res = await client.get(f"{C}/pricing")
    assert res.status_code == 200
    body = res.json()
    assert body["prices_as_of"] == "2026-12-01" and body["verified"] is False
    by_model = {m["model"]: m for m in body["embedding_models"]}
    assert by_model["text-embedding-3-small"]["price_per_million_tokens"] == 0.02
    assert by_model["retrivex-hash-384"]["free"] is True
    assert {m["model"] for m in body["llm_models"]} >= {"gpt-4o-mini", "gpt-4o", "fake"}
    assert body["rerank"]["price_per_1000_searches"] == 1.0
    assert body["unit"] == "USD per 1,000,000 tokens"


async def test_estimates_require_sign_in(client: httpx.AsyncClient) -> None:
    for path in ("estimate-ingestion", "estimate-query", "compare"):
        assert (await client.post(f"{C}/{path}", json={})).status_code == 401


async def test_estimate_ingestion(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    res = await client.post(
        f"{C}/estimate-ingestion",
        headers=headers,
        json={"doc_char_count": 10_000, "contextual_chunking": True},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["estimated_chunks"] == 22
    assert body["embedding_cost"] == pytest.approx(0.000099)  # contexts are embedded too
    assert body["contextual_chunking_cost"] == pytest.approx(0.010487)
    assert body["total_ingestion_cost"] == pytest.approx(0.010587)
    assert body["prices_as_of"] == "2026-12-01" and body["prices_verified"] is False


async def test_unknown_model_is_422_never_zero(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    res = await client.post(
        f"{C}/estimate-ingestion",
        headers=headers,
        json={"doc_char_count": 10_000, "embedding_model": "made-up"},
    )
    assert res.status_code == 422
    error = res.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"]["model"] == "made-up" and error["details"]["kind"] == "embedding"
    assert "text-embedding-3-small" in error["details"]["known_models"]
    res = await client.post(f"{C}/estimate-query", headers=headers, json={"llm_model": "made-up"})
    assert res.status_code == 422 and res.json()["error"]["details"]["kind"] == "llm"
    res = await client.post(
        f"{C}/compare",
        headers=headers,
        json={"doc_char_count": 1000, "configs": [{}, {"embedding_model": "made-up"}]},
    )
    assert res.status_code == 422


async def test_estimate_query_with_rerank_and_projections(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    res = await client.post(
        f"{C}/estimate-query",
        headers=headers,
        json={"rerank": True, "augmentation": ["hyde"], "queries_per_month": 5000},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["generation_input_tokens"] == 1030
    assert body["breakdown"]["rerank"] == 0.001
    assert [p["queries"] for p in body["monthly"]] == [1000, 10000, 5000]
    assert body["monthly"][1]["total_cost"] == pytest.approx(body["per_query_cost"] * 10_000)


async def test_compare_keeps_order_and_rejects_empty(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    res = await client.post(
        f"{C}/compare",
        headers=headers,
        json={
            "doc_char_count": 10_000,
            "configs": [
                {"chunk_size": 256, "overlap": 0},
                {"embedding_model": "retrivex-hash-384", "llm_model": "fake"},
            ],
        },
    )
    assert res.status_code == 200
    results = res.json()["results"]
    assert [r["index"] for r in results] == [0, 1]
    assert results[0]["ingestion"]["estimated_chunks"] == 40
    assert results[1]["ingestion"]["total_ingestion_cost"] == 0.0
    assert results[1]["first_month_total"] == 0.0
    empty = await client.post(
        f"{C}/compare", headers=headers, json={"doc_char_count": 10, "configs": []}
    )
    assert empty.status_code == 422 and empty.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_compare_refuses_too_many_configs(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    res = await client.post(
        f"{C}/compare", headers=headers, json={"doc_char_count": 10, "configs": [{}] * 21}
    )
    assert res.status_code == 422 and res.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_request_validation(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    for body in (
        {"doc_char_count": 0},
        {"doc_char_count": 100, "chunk_size": 32},
        {"doc_char_count": 100, "chunk_size": 100, "overlap": 100},
        {"doc_char_count": 100, "surprise": 1},
    ):
        res = await client.post(f"{C}/estimate-ingestion", headers=headers, json=body)
        assert res.status_code == 422, body
    res = await client.post(f"{C}/estimate-query", headers=headers, json={"top_k": 0})
    assert res.status_code == 422


async def test_huge_numbers_are_refused(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    huge = 10**400  # would overflow the float arithmetic
    for path, body in (
        ("estimate-ingestion", {"doc_char_count": huge}),
        ("estimate-query", {"avg_chunk_tokens": huge}),
        ("compare", {"doc_char_count": huge, "configs": [{}]}),
        ("compare", {"doc_char_count": 10, "configs": [{"avg_chunk_tokens": huge}]}),
    ):
        res = await client.post(f"{C}/{path}", headers=headers, json=body)
        assert res.status_code == 422, (path, res.status_code)
        assert res.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_contexts_and_augmentations_use_the_servers_model(
    database_url: str, app: FastAPI, client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    app.state.settings = app.state.settings.model_copy(
        update={"llm_model": "gpt-4o", "contextual_max_doc_chars": 2_000}
    )
    res = await client.post(
        f"{C}/estimate-ingestion",
        headers=headers,
        json={"doc_char_count": 10_000, "contextual_chunking": True},
    )
    assert res.json()["llm_model"] == "gpt-4o"
    # 22 chunks of (2,000 document + 512 chunk + 600 prompt) / 4 tokens
    assert res.json()["breakdown"]["contextual_input_tokens"] == 22 * 778
    res = await client.post(
        f"{C}/compare",
        headers=headers,
        json={
            "doc_char_count": 10_000,
            "configs": [
                {"contextual_chunking": True, "llm_model": "fake", "augmentation": ["hyde"]}
            ],
        },
    )
    [result] = res.json()["results"]
    assert result["ingestion"]["llm_model"] == "gpt-4o"
    assert result["ingestion"]["contextual_chunking_cost"] > 0
    assert result["query"]["breakdown"]["augmentation_llm"] > 0
    assert result["query"]["breakdown"]["generation"] == 0.0
