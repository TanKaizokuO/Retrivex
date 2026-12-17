"""Embedding catalogue endpoints.

covers: F-EMB-07
"""

import httpx

E = "/api/v1/embeddings"


async def test_list_and_detail(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    listing = (await client.get(f"{E}/models", headers=h)).json()
    ids = [m["id"] for m in listing["models"]]
    assert listing["total"] == len(ids) and "retrivex-hash-384" in ids
    hash_model = next(m for m in listing["models"] if m["id"] == "retrivex-hash-384")
    assert hash_model["available"] is True and hash_model["dimensions"] == 384
    assert hash_model["price_verified"] is False

    one = await client.get(f"{E}/models/text-embedding-3-small", headers=h)
    assert one.status_code == 200 and one.json()["dimensions"] == 1536
    assert one.json()["available"] is False and "OPENAI_API_KEY" in one.json()["unavailable_reason"]
    slashed = await client.get(f"{E}/models/BAAI/bge-small-en-v1.5", headers=h)
    assert slashed.status_code == 200 and slashed.json()["id"] == "BAAI/bge-small-en-v1.5"
    missing = await client.get(f"{E}/models/nope", headers=h)
    assert missing.status_code == 404 and missing.json()["error"]["details"]["id"] == "nope"


async def test_recommend_ranks_by_tags_then_quality_tier(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    h = await signup()
    legal = (await client.post(f"{E}/recommend", json={"doc_type": "legal"}, headers=h)).json()
    assert legal["known_doc_type"] is True and "long_documents" in legal["tags"]
    ranked = legal["recommendations"]
    scores = [r["score"] for r in ranked]
    assert scores == sorted(scores, reverse=True)
    assert ranked[0]["model"]["id"] == "embed-v4.0"  # long_documents match + premium tier
    assert ranked[0]["matched_tags"] == ["long_documents"] and ranked[0]["available"] is False
    assert legal["best_available"] in {r["model"]["id"] for r in ranked if r["available"]}
    assert legal["best_available"] is not None

    unknown = (await client.post(f"{E}/recommend", json={"doc_type": "Poetry"}, headers=h)).json()
    assert unknown["known_doc_type"] is False and unknown["tags"] == ["poetry"]
    assert {r["score"] for r in unknown["recommendations"]} == {0}  # nothing matches; tier order
    assert unknown["recommendations"][0]["model"]["quality_tier"] == "premium"

    assert (await client.post(f"{E}/recommend", json={}, headers=h)).status_code == 422


async def test_compare(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    ok = await client.post(
        f"{E}/compare", json={"model_ids": ["retrivex-hash-768", "retrivex-hash-384"]}, headers=h
    )
    assert ok.status_code == 200
    assert [m["id"] for m in ok.json()["models"]] == ["retrivex-hash-768", "retrivex-hash-384"]
    assert ok.json()["total"] == 2
    partly = await client.post(
        f"{E}/compare", json={"model_ids": ["retrivex-hash-384", "nope", "also-nope"]}, headers=h
    )
    assert partly.status_code == 404
    assert partly.json()["error"]["details"]["unknown_ids"] == ["nope", "also-nope"]
    assert "nope" in partly.json()["error"]["message"]
    assert (await client.post(f"{E}/compare", json={"model_ids": []}, headers=h)).status_code == 422


async def test_requires_sign_in(client: httpx.AsyncClient) -> None:
    assert (await client.get(f"{E}/models")).status_code == 401
