"""Chunking preview endpoint. covers: F-CHK-12, F-CHK-01, F-CHK-07, F-CHK-10, F-CHK-11, X-RL-01"""

import httpx
from fastapi import FastAPI

from retrivex.config import Settings
from retrivex.main import create_app

URL = "/api/v1/preview/chunking"
TEXT = (
    "# Title\n\nFirst paragraph here. It has two sentences.\n\n## Part\n\nSecond paragraph body.\n"
)


async def test_valid_config_returns_preview_ids_and_metrics(
    client: httpx.AsyncClient, signup
) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    resp = await client.post(
        URL,
        json={"text": TEXT, "config": {"method": "recursive", "chunk_size": 40, "overlap": 5}},
        headers=h,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [c["id"] for c in body["chunks"]] == [f"preview_{i}" for i in range(len(body["chunks"]))]
    for c in body["chunks"]:
        assert TEXT[c["start"] : c["end"]] == c["text"] and len(c["text"]) <= 40
    m = body["metrics"]
    assert m["count"] == len(body["chunks"]) > 2
    assert m["min"] <= m["avg_size"] <= m["max"] <= 40
    assert m["coverage"] == 1.0
    assert body["method"] == "recursive" and body["context"] is None


async def test_defaults_when_config_is_omitted(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    resp = await client.post(URL, json={"text": TEXT}, headers=h)
    assert resp.status_code == 200
    assert resp.json()["method"] == "recursive" and resp.json()["metrics"]["count"] == 1


async def test_overlap_equal_to_size_is_rejected_fast(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    resp = await client.post(
        URL, json={"text": TEXT, "config": {"chunk_size": 50 + 0, "overlap": 50}}, headers=h
    )
    # chunk_size below the 32 minimum is not the point here: 50/50 is rejected by the overlap rule.
    assert resp.status_code == 422
    assert "overlap" in resp.text


async def test_invalid_inputs(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    too_long = await client.post(URL, json={"text": "x" * 200_001}, headers=h)
    assert too_long.status_code == 422
    at_limit = await client.post(URL, json={"text": "word " * 40_000}, headers=h)
    assert at_limit.status_code == 200
    unknown = await client.post(
        URL, json={"text": TEXT, "config": {"method": "agentic"}}, headers=h
    )
    assert unknown.status_code == 400
    assert "Unknown chunking method" in unknown.json()["error"]["message"]
    extra = await client.post(URL, json={"text": TEXT, "bogus": 1}, headers=h)
    assert extra.status_code == 422
    bad_window = await client.post(
        URL,
        json={
            "text": TEXT,
            "config": {"method": "sentence_window", "window_size": 2, "window_overlap": 2},
        },
        headers=h,
    )
    assert bad_window.status_code == 422 and "window_overlap" in bad_window.text
    empty = await client.post(URL, json={"text": ""}, headers=h)
    assert empty.status_code == 200 and empty.json()["metrics"]["count"] == 0


async def test_requires_sign_in(client: httpx.AsyncClient) -> None:
    resp = await client.post(URL, json={"text": TEXT})
    assert resp.status_code == 401


async def test_every_strategy_previews(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    for method in (
        "fixed", "sentence", "paragraph", "recursive", "heading_based", "code_aware",
        "sentence_window", "semantic", "contextual",
    ):  # fmt: skip
        resp = await client.post(
            URL,
            json={"text": TEXT, "config": {"method": method, "chunk_size": 64, "overlap": 8}},
            headers=h,
        )
        assert resp.status_code == 200, (method, resp.text)
        assert resp.json()["metrics"]["coverage"] == 1.0, method


async def test_heading_based_preview_has_levels(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    resp = await client.post(
        URL, json={"text": TEXT, "config": {"method": "heading_based"}}, headers=h
    )
    chunks = resp.json()["chunks"]
    assert [c["metadata"]["level"] for c in chunks] == [1, 2]
    assert chunks[1]["metadata"]["heading_path"] == ["Title", "Part"]


async def test_semantic_preview_labels_the_embedder(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    resp = await client.post(URL, json={"text": TEXT, "config": {"method": "semantic"}}, headers=h)
    assert resp.status_code == 200
    assert resp.json()["embedding_model"] == "retrivex-hash-384"


async def test_contextual_preview_uses_the_offline_llm_and_says_so(
    client: httpx.AsyncClient, signup
) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    resp = await client.post(
        URL,
        json={
            "text": TEXT,
            "title": "Demo",
            "config": {"method": "contextual", "chunk_size": 64, "overlap": 0},
        },
        headers=h,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    first = body["chunks"][0]
    assert first["text"] == TEXT[first["start"] : first["end"]]
    assert first["metadata"]["context"].startswith("Document: Demo. Section: Title.")
    assert first["metadata"]["embed_text"] == first["metadata"]["context"] + "\n\n" + first["text"]
    assert first["metadata"]["context_source"] == "deterministic"
    assert body["context"]["provider"] == "fake" and body["context"]["failures"] == 0


async def test_model_strategies_are_rate_limited_but_plain_ones_are_not(database_url: str) -> None:
    app: FastAPI = create_app(
        Settings(database_url=database_url, environment="test", rate_limit_per_minute=2)
    )
    creds = {"email": "rl@example.com", "password": "password-123"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        await c.post("/api/v1/auth/register", json=creds)
        token = (await c.post("/api/v1/auth/login", json=creds)).json()["access_token"]
        h = {"Authorization": f"Bearer {token}"}
        c.cookies.clear()
        contextual = {"text": TEXT, "config": {"method": "contextual"}}
        codes = [(await c.post(URL, json=contextual, headers=h)).status_code for _ in range(3)]
        plain = [(await c.post(URL, json={"text": TEXT}, headers=h)).status_code for _ in range(5)]
    await app.state.engine.dispose()
    assert codes == [200, 200, 429]
    assert plain == [200] * 5
