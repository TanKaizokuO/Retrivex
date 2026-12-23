"""Strategy guide endpoints: public reads, filters, compare and decision trees.

covers: F-GDE-01, F-GDE-02, F-GDE-03, F-GDE-04, F-UI-26
"""

from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.integration

G = "/api/v1/guide"


async def ids(client: httpx.AsyncClient, path: str, **params: Any) -> list[str]:
    response = await client.get(f"{G}{path}", params=params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


async def test_list_is_public_paged_and_filtered_by_category(client: httpx.AsyncClient) -> None:
    body = (await client.get(f"{G}/strategies")).json()
    assert (body["total"], body["page"], body["per_page"], len(body["items"])) == (39, 1, 100, 39)
    for category, count in (("chunking", 8), ("retrieval", 18), ("reranking", 13)):
        assert len(await ids(client, "/strategies", category=category)) == count
    second = (await client.get(f"{G}/strategies", params={"page": 2, "per_page": 30})).json()
    assert (second["total"], len(second["items"])) == (39, 9)
    for category in ("unknown", "Chunking"):
        response = await client.get(f"{G}/strategies", params={"category": category})
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_search_and_filters_combine(client: httpx.AsyncClient) -> None:
    assert "keyword" in await ids(client, "/strategies", q="table")
    found = await ids(
        client, "/strategies", category="retrieval", q="table", cost="free", requires_llm="false"
    )
    assert "keyword" in found
    assert "fixed" not in found
    assert await ids(client, "/strategies", requires_gpu="true") == []
    for params in ({"cost": "cheap"}, {"complexity": "Low"}, {"per_page": 0}):
        assert (await client.get(f"{G}/strategies", params=params)).status_code == 422


async def test_detail_and_pairs(client: httpx.AsyncClient) -> None:
    body = (await client.get(f"{G}/strategies/hybrid")).json()
    assert body["category"] == "retrieval"
    assert body["available"] is True
    assert body["example_config"] == {"method": "hybrid", "top_k": 5, "alpha": 0.7}
    retriever = await client.get(
        f"{G}/strategies/sentence_window", params={"category": "retrieval"}
    )
    assert retriever.json()["name"] == "Sentence Window Retrieval"
    assert await ids(client, "/strategies/hybrid/pairs") == ["recursive", "cross_encoder"]
    for path in ("/strategies/nope", "/strategies/nope/pairs"):
        assert (await client.get(f"{G}{path}")).status_code == 404


async def test_compare(client: httpx.AsyncClient) -> None:
    assert await ids(client, "/compare", ids="hybrid,mmr") == ["hybrid", "mmr"]
    assert len(await ids(client, "/compare", ids="hybrid, mmr,keyword")) == 3
    assert await ids(client, "/compare", ids="contextual,bm25", category="reranking") == [
        "contextual",
        "bm25",
    ]
    for bad in ("hybrid", "hybrid,mmr,keyword,hyde", "a,b,c,d", "", "hybrid,hybrid"):
        response = await client.get(f"{G}/compare", params={"ids": bad})
        assert response.status_code == 400, bad
        assert response.json()["error"]["code"] == "BAD_REQUEST"
    unknown = await client.get(f"{G}/compare", params={"ids": "hybrid,mmr,nope"})
    assert unknown.status_code == 404


@pytest.mark.parametrize("category", ["chunking", "retrieval", "reranking"])
async def test_decision_tree(client: httpx.AsyncClient, category: str) -> None:
    response = await client.get(f"{G}/decision-tree/{category}")
    assert response.status_code == 200
    body = response.json()
    assert body["category"] == category
    assert body["tree"]["question"]
    assert len(body["tree"]["options"]) >= 2


async def test_decision_tree_of_another_category_is_400(client: httpx.AsyncClient) -> None:
    response = await client.get(f"{G}/decision-tree/other")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "BAD_REQUEST"
