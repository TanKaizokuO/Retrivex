"""Query endpoints on real Postgres: every method, augmentation, tracing, enrichment and limits.

covers: F-QRY-01, F-QRY-02, F-QRY-05, F-QRY-06, F-QRY-07, F-RET-06, F-RET-11, X-TRC-01, X-RL-01
"""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI

from retrivex.config import Settings
from retrivex.ingest.processing import JOB_KIND as PROCESS_KIND
from retrivex.ingest.processing import process_document
from retrivex.jobs.worker import Worker
from retrivex.main import create_app
from retrivex.providers.embeddings.hash import HashEmbedder
from retrivex.providers.llm.openai_compat import OpenAICompatLLM
from retrivex.retrieval import augment
from retrivex.retrieval.registry import available_names
from retrivex.services import chunking_service, query_service

P = "/api/v1/projects"
CHAT_URL = "https://llm.example.test/v1/chat/completions"

TOPICS = {
    "astronomy.txt": (
        "Astronomy notes. A telescope gathers light from distant galaxies and nebulae. "
        "Astronomers measure the redshift of galaxies to estimate how fast the universe expands. "
        "Orbits of planets follow elliptical paths around the star. " * 6
    ),
    "cooking.txt": (
        "Cooking notes. Bring a large pot of salted water to a rolling boil. "
        "Add the pasta and boil it for ten minutes, stirring occasionally. "
        "Season the sauce with salt and fresh herbs before serving. " * 6
    ),
    "gardening.md": (
        "Gardening notes. Tomato seedlings need sunlight and regular watering in spring. "
        "Compost improves the soil and helps roses and beans grow strong roots. "
        "Prune the apple tree in winter to encourage new branches. " * 6
    ),
}
CONFIG = {"method": "recursive", "chunk_size": 200, "overlap": 20}
QUERY = "salted water rolling boil"


@pytest.fixture(autouse=True)
def _fresh_cache() -> None:
    augment.DEFAULT_CACHE.clear()


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(tmp_path / "uploads"),
        job_backoff_base_seconds=0,
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return Worker(
        app.state.sessionmaker,
        settings,
        handlers={
            PROCESS_KIND: process_document,
            chunking_service.JOB_KIND: chunking_service.run_project_chunking,
        },
    )


@pytest.fixture
async def corpus(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> AsyncIterator[tuple[str, dict[str, str], dict[str, str]]]:
    """A chunked and embedded project: (project id, headers, filename -> document id)."""
    headers = await signup()
    pid = (await client.post(P, json={"name": "query"}, headers=headers)).json()["id"]
    ids: dict[str, str] = {}
    for name, body in TOPICS.items():
        resp = await client.post(
            f"{P}/{pid}/documents", files={"file": (name, body.encode())}, headers=headers
        )
        assert resp.status_code == 201, resp.text
        ids[name] = resp.json()["id"]
    assert await worker.run_until_idle() == 3
    resp = await client.post(f"{P}/{pid}/chunk", json={"config": CONFIG}, headers=headers)
    assert resp.status_code == 202, resp.text
    await worker.run_until_idle()
    job = (await client.get(f"/api/v1/jobs/{resp.json()['job_id']}", headers=headers)).json()
    assert job["status"] == "completed", job
    yield pid, headers, ids


async def ask(
    client: httpx.AsyncClient,
    pid: str,
    headers: dict[str, str],
    path: str = "query",
    **body: Any,
) -> httpx.Response:
    payload = {"query": QUERY, **body}
    return await client.post(f"{P}/{pid}/{path}", json=payload, headers=headers)


def stages(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["name"]: s for s in body["trace"]["stages"]}


# --- every method ---------------------------------------------------------------------------------


async def test_every_available_method_returns_results(client: httpx.AsyncClient, corpus) -> None:  # type: ignore[no-untyped-def]
    # covers: F-QRY-01, F-RET-06, F-RET-11
    pid, h, ids = corpus
    names = [*available_names(), "vector"]
    assert len(names) == 12
    for name in names:
        resp = await ask(client, pid, h, method=name, top_k=5)
        assert resp.status_code == 200, (name, resp.text)
        body = resp.json()
        assert body["results"], name
        assert len(body["results"]) <= 5
        assert body["status"] == "ok", (name, body["notes"])
        assert body["embedding"] == {
            "model": "retrivex-hash-384",
            "provider": "retrivex",
            "dim": 384,
        }
        assert [r["rank"] for r in body["results"]] == list(range(1, len(body["results"]) + 1))
        top = body["results"][0]
        assert top["filename"] == "cooking.txt" and top["document_id"] == ids["cooking.txt"], name
        expected_stage = "semantic" if name == "vector" else name
        assert body["method"] == expected_stage and top["stage"] == expected_stage
        assert set(stages(body)) == {"embed", "augment", "retrieve"}, name


async def test_trace_has_embed_augment_and_retrieve_stages(
    client: httpx.AsyncClient, corpus
) -> None:  # type: ignore[no-untyped-def]
    # covers: X-TRC-01
    pid, h, _ = corpus
    plain = (await ask(client, pid, h, method="hybrid")).json()
    st = stages(plain)
    assert [s["name"] for s in plain["trace"]["stages"]] == ["embed", "augment", "retrieve"]
    assert st["embed"]["provider"] == "retrivex" and st["embed"]["model"] == "retrivex-hash-384"
    assert st["embed"]["status"] == "ok" and st["embed"]["ms"] >= 0
    assert st["augment"]["status"] == "skipped"
    assert st["retrieve"]["detail"]["strategy"] == "hybrid"
    assert st["retrieve"]["detail"]["results"] == len(plain["results"])
    assert plain["trace"]["total_ms"] >= st["embed"]["ms"]
    assert plain["augmentation"] is None

    aug = (await ask(client, pid, h, method="hybrid", augmentation="hyde")).json()
    a = stages(aug)["augment"]
    assert a["status"] == "ok" and a["provider"] == "fake" and a["model"] == "fake"
    assert a["tokens"] > 0 and a["cost_usd"] == 0.0
    assert aug["augmentation"]["kind"] == "hyde" and aug["augmentation"]["source"] == "fake"
    assert aug["augmentation"]["metadata"]["original_query"] == QUERY
    assert len(aug["augmentation"]["metadata"]["hyde_document"]) <= 200
    assert aug["trace"]["cost_usd"] == 0.0


async def test_embeddings_made_while_retrieving_are_priced(
    client: httpx.AsyncClient, corpus, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    # sentence_window embeds sentences of its own: a total without them is a partial sum
    pid, h, _ = corpus
    monkeypatch.setattr(query_service, "is_paid", lambda provider: True)
    monkeypatch.setattr(HashEmbedder, "price_per_million_tokens", 1000.0)
    body = (await ask(client, pid, h, method="sentence_window")).json()
    st = stages(body)
    assert st["retrieve"]["tokens"] > 0 and st["retrieve"]["detail"]["tokens_estimated"] is True
    assert st["retrieve"]["cost_usd"] == pytest.approx(st["retrieve"]["tokens"] * 1000 / 1e6)
    assert body["trace"]["cost_usd"] == pytest.approx(
        st["embed"]["cost_usd"] + st["retrieve"]["cost_usd"]
    )
    plain = (await ask(client, pid, h, method="semantic")).json()
    assert plain["trace"]["cost_usd"] == pytest.approx(stages(plain)["embed"]["cost_usd"])


# --- augmentation ---------------------------------------------------------------------------------


async def test_multi_query_variants_and_the_cache(client: httpx.AsyncClient, corpus) -> None:  # type: ignore[no-untyped-def]
    # covers: F-QRY-05
    pid, h, _ = corpus
    first = (await ask(client, pid, h, method="mmr", augmentation="multi_query", variants=3)).json()
    queries = first["augmentation"]["queries"]
    assert queries[0] == QUERY and 2 <= len(queries) <= 3  # the original counts toward 3
    assert first["augmentation"]["cached"] is False and first["method"] == "mmr"
    assert first["results"] and len(first["results"]) <= 5
    second = (
        await ask(client, pid, h, method="mmr", augmentation="multi_query", variants=3)
    ).json()
    assert second["augmentation"]["cached"] is True and second["augmentation"]["calls"] == 0
    assert [r["chunk_id"] for r in second["results"]] == [r["chunk_id"] for r in first["results"]]
    one = (await ask(client, pid, h, augmentation="multi_query", variants=1)).json()
    assert one["augmentation"]["queries"] == [QUERY]


async def test_expansion_reports_the_expanded_query(client: httpx.AsyncClient, corpus) -> None:  # type: ignore[no-untyped-def]
    # covers: F-QRY-07
    pid, h, _ = corpus
    body = (
        await ask(client, pid, h, query="cost of a fast start", augmentation="expansion")
    ).json()
    expanded = body["augmentation"]["metadata"]["expanded_query"]
    assert expanded.startswith("cost of a fast start") and "price" in expanded
    assert body["augmentation"]["queries"] == [expanded]


async def test_an_llm_failure_is_reported_and_results_come_from_the_original_query(
    client: httpx.AsyncClient, corpus, app: FastAPI
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-QRY-05, F-QRY-06, F-QRY-07
    pid, h, _ = corpus
    baseline = (await ask(client, pid, h, method="hybrid")).json()
    app.state.llm = OpenAICompatLLM(
        base_url="https://llm.example.test/v1", api_key="k", default_model="gpt-4o-mini", retries=0
    )
    for kind in ("multi_query", "hyde", "expansion"):
        with respx.mock(assert_all_called=False) as router:
            route = router.post(CHAT_URL).respond(500, json={"error": {"message": "down"}})
            resp = await ask(client, pid, h, method="hybrid", augmentation=kind)
            assert route.called
        assert resp.status_code == 200, resp.text
        body = resp.json()
        aug = body["augmentation"]
        assert aug["status"] == "failed" and "HTTP 500" in aug["error"], kind
        assert "down" not in aug["error"], kind  # the provider's own text is never shown
        assert aug["queries"] == [QUERY] and aug["source"] == "llm"  # never prompt text
        assert aug["provider"] == "openai_compat"
        assert body["status"] == "degraded"
        assert any("augmentation failed" in n for n in body["notes"])
        assert stages(body)["augment"]["status"] == "failed"
        assert [r["chunk_id"] for r in body["results"]] == [
            r["chunk_id"] for r in baseline["results"]
        ], kind


# --- validation and errors ------------------------------------------------------------------------


async def test_validation_and_retrieval_errors(client: httpx.AsyncClient, corpus) -> None:  # type: ignore[no-untyped-def]
    # covers: F-QRY-01
    pid, h, _ = corpus
    for field, value in (("top_k", 0), ("top_k", 101), ("fetch_k", 201), ("alpha", 1.5)):
        resp = await ask(client, pid, h, **{field: value})
        assert resp.status_code == 422, (field, value)
    assert (await ask(client, pid, h, variants=6)).status_code == 422
    assert (await ask(client, pid, h, query="   ")).status_code == 422
    assert (await ask(client, pid, h, bogus=1)).status_code == 422

    unknown = await ask(client, pid, h, method="nonsense")
    assert unknown.status_code == 400
    err = unknown.json()["error"]
    assert err["code"] == "BAD_REQUEST" and err["details"]["reason"] == "strategy_unknown"
    unavailable = await ask(client, pid, h, method="self_query")
    assert unavailable.status_code == 400
    assert unavailable.json()["error"]["details"]["reason"] == "strategy_unavailable"
    conflict = await ask(client, pid, h, method="hyde", augmentation="multi_query")
    assert conflict.json()["error"]["details"]["reason"] == "conflicting_augmentation"
    bad_child = await ask(client, pid, h, method="ensemble", children=["ensemble"])
    assert bad_child.status_code == 400
    assert bad_child.json()["error"]["details"]["reason"] == "invalid_ensemble_child"
    no_model = await ask(client, pid, h, embedding_model="not-a-model")
    assert no_model.status_code == 400
    unavailable_model = await ask(client, pid, h, embedding_model="text-embedding-3-small")
    assert unavailable_model.status_code == 503  # no OPENAI_API_KEY: an explicit error
    assert unavailable_model.json()["error"]["details"]["reason"] == "missing_api_key"


async def test_projects_are_private_and_auth_is_required(
    client: httpx.AsyncClient, corpus, signup
) -> None:  # type: ignore[no-untyped-def]
    pid, h, _ = corpus
    other = await signup("b@example.com")
    for path in ("query", "query/enriched"):
        resp = await ask(client, pid, other, path)
        assert resp.status_code == 404 and resp.json()["error"]["details"]["resource"] == "project"
        assert (await client.post(f"{P}/{pid}/{path}", json={"query": "x"})).status_code == 401
    missing = await ask(client, str(uuid.uuid4()), h)
    assert missing.status_code == 404


async def test_query_routes_are_rate_limited(database_url: str, tmp_path: Path) -> None:
    # covers: X-RL-01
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
        pid = (await client.post(P, json={"name": "limit"}, headers=h)).json()["id"]
        codes = [(await ask(client, pid, h)).status_code for _ in range(3)]
        assert codes == [200, 200, 429]
    await app.state.engine.dispose()


# --- filters and the other embedding model --------------------------------------------------------


async def test_filters_apply_before_ranking(client: httpx.AsyncClient, corpus) -> None:  # type: ignore[no-untyped-def]
    # covers: F-QRY-01
    pid, h, ids = corpus
    md = (await ask(client, pid, h, top_k=5, filters={"file_type": "md"})).json()
    assert len(md["results"]) == 5
    assert {r["filename"] for r in md["results"]} == {"gardening.md"}
    one = (
        await ask(client, pid, h, method="mmr", filters={"document_ids": [ids["astronomy.txt"]]})
    ).json()
    assert one["results"] and {r["document_id"] for r in one["results"]} == {ids["astronomy.txt"]}
    foreign = (await ask(client, pid, h, filters={"document_ids": [str(uuid.uuid4())]})).json()
    assert foreign["results"] == []


async def test_a_second_model_queries_its_own_vectors(
    client: httpx.AsyncClient, corpus, worker: Worker
) -> None:  # type: ignore[no-untyped-def]
    pid, h, _ = corpus
    none = (
        await ask(client, pid, h, embedding_model="retrivex-hash-768", method="semantic")
    ).json()
    assert none["results"] == [] and none["embedding"]["dim"] == 768  # not embedded for 768 yet
    resp = await client.post(
        f"{P}/{pid}/chunk",
        json={"config": CONFIG, "embedding_model": "retrivex-hash-768"},
        headers=h,
    )
    assert resp.status_code == 202, resp.text
    await worker.run_until_idle()
    got = (await ask(client, pid, h, embedding_model="retrivex-hash-768", method="semantic")).json()
    assert got["results"] and got["results"][0]["filename"] == "cooking.txt"


# --- the enriched endpoint ------------------------------------------------------------------------


async def test_enriched_adds_timings_score_stats_and_coverage(
    client: httpx.AsyncClient, corpus
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-QRY-02
    pid, h, _ = corpus
    resp = await ask(client, pid, h, "query/enriched", method="hybrid", top_k=4)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    plain = (await ask(client, pid, h, method="hybrid", top_k=4)).json()
    assert [r["chunk_id"] for r in body["results"]] == [r["chunk_id"] for r in plain["results"]]
    m = body["metrics"]
    scores = [r["score"] for r in body["results"]]
    assert m["scores"]["count"] == 4
    assert m["scores"]["max"] == max(scores) and m["scores"]["min"] == min(scores)
    assert m["scores"]["spread"] == pytest.approx(max(scores) - min(scores))
    ordered = sorted(scores, reverse=True)
    assert m["scores"]["top_gap"] == pytest.approx(ordered[0] - ordered[1])
    assert m["scores"]["mean"] == pytest.approx(sum(scores) / 4)
    index = m["index"]
    assert index["total_chunks"] > 3 and index["embedded_chunks"] == index["total_chunks"]
    assert index["coverage_pct"] == 100.0 and index["avg_chunk_chars"] > 0
    assert m["embedding_ms"] >= 0 and m["retrieval_ms"] >= 0 and m["total_ms"] >= m["retrieval_ms"]
    assert isinstance(m["comparison_hint"], str) and m["comparison_hint"]


async def test_enriched_honours_every_method_and_augmentation(
    client: httpx.AsyncClient, corpus
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-QRY-02
    pid, h, _ = corpus
    parent = (await ask(client, pid, h, "query/enriched", method="parent_document")).json()
    assert parent["method"] == "parent_document" and parent["results"]
    assert parent["results"][0]["metadata"]["parent_expansion"] == "neighbours"
    aug = (
        await ask(client, pid, h, "query/enriched", method="mmr", augmentation="multi_query")
    ).json()
    assert aug["augmentation"]["kind"] == "multi_query" and aug["metrics"]["augmentation_ms"] >= 0
    for name in available_names():
        resp = await ask(client, pid, h, "query/enriched", method=name)
        assert resp.status_code == 200 and resp.json()["results"], name


async def test_coverage_is_embedded_over_total(
    client: httpx.AsyncClient, corpus, app: FastAPI
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-QRY-02
    pid, h, _ = corpus
    async with app.state.sessionmaker() as session:
        from sqlalchemy import text

        await session.execute(
            text(
                "DELETE FROM chunk_embeddings WHERE chunk_id IN "
                "(SELECT id FROM chunks WHERE project_id = :p ORDER BY id "
                "LIMIT (SELECT count(*) / 4 FROM chunks WHERE project_id = :p))"
            ),
            {"p": uuid.UUID(pid)},
        )
        await session.commit()
    body = (await ask(client, pid, h, "query/enriched")).json()
    index = body["metrics"]["index"]
    assert index["coverage_pct"] == pytest.approx(
        index["embedded_chunks"] / index["total_chunks"] * 100, abs=0.01
    )
    assert 0 < index["coverage_pct"] < 100
    assert "% of chunks have a vector" in body["metrics"]["comparison_hint"]


async def test_an_empty_project_returns_no_results_and_zero_coverage(
    client: httpx.AsyncClient, signup
) -> None:  # type: ignore[no-untyped-def]
    h = await signup("empty@example.com")
    pid = (await client.post(P, json={"name": "empty"}, headers=h)).json()["id"]
    body = (await ask(client, pid, h, "query/enriched")).json()
    assert body["results"] == [] and body["metrics"]["index"]["coverage_pct"] == 0.0
    assert body["metrics"]["scores"]["max"] is None
    assert "embed the project" in body["metrics"]["comparison_hint"]
