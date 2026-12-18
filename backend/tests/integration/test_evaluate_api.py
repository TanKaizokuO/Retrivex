"""The stateless evaluation endpoints on the real app (auth, rate limit, error envelope).

covers: F-EVL-01, F-EVL-02, F-EVL-03, F-EVL-04, F-EVL-05, F-EVL-06, F-EVL-07, F-EVL-08, X-RL-01
"""

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from retrivex.config import Settings
from retrivex.main import create_app
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLMResult, LLMTask, Message
from retrivex.providers.llm.fake import FakeLLM

E = "/api/v1/evaluate"
PASTA = "Bring a large pot of salted water to a rolling boil. Add the pasta and boil it."
SPACE = "Telescopes gather light from distant galaxies."


def payload(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "question": "How do I boil pasta in salted water?",
        "answer": "Boil the pasta in a large pot of salted water.",
        "context_chunks": [
            {"text": PASTA, "relevance_label": True},
            {"text": SPACE, "relevance_label": False},
        ],
    }
    return body | overrides


@pytest.fixture
async def headers(signup) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return await signup()


class StubLLM(FakeLLM):
    """The fake model with a failing task."""

    def __init__(self, fail: LLMTask | None = None) -> None:
        self.fail = fail

    async def complete(  # type: ignore[override]
        self, messages: list[Message], *, task: LLMTask = LLMTask.GENERIC, **kwargs: Any
    ) -> LLMResult:
        if task == self.fail:
            raise ProviderError("provider is down", provider="stub", reason="upstream_error")
        return await FakeLLM().complete(messages, task=task, **kwargs)


async def test_requires_authentication(client: httpx.AsyncClient) -> None:
    for path in ("run", "run/batch", "chunk-quality"):
        assert (await client.post(f"{E}/{path}", json={})).status_code == 401
    assert (await client.get(f"{E}/metrics")).status_code == 401


async def test_metric_catalogue(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    body = (await client.get(f"{E}/metrics", headers=headers)).json()
    by_name = {m["name"]: m for m in body["metrics"]}
    for name in (
        "faithfulness",
        "answer_relevancy",
        "context_precision",
        "context_recall",
        "hit_rate",
        "mrr",
    ):
        assert name in by_name  # the six of the spec
    assert {"mrr@k", "ndcg@k", "recall@k"} <= set(by_name)
    assert [n for n, m in by_name.items() if m["needs_ground_truth"]] == ["context_recall"]
    assert by_name["hit_rate"]["needs_labels"] and by_name["faithfulness"]["needs_llm"]
    assert by_name["answer_relevancy"]["needs_embedder"]
    assert body["default_top_k"] == 5 and "greater than 0" in body["label_rule"]


async def test_default_run_scores_with_the_offline_providers(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await client.post(f"{E}/run", json=payload(), headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    names = [r["name"] for r in body["results"]]
    # defaults plus the label metrics, because every chunk is labelled
    assert names == [
        "faithfulness",
        "answer_relevancy",
        "context_precision",
        "hit_rate",
        "mrr",
    ]
    assert body["providers"] == {"llm": "fake", "embedding": "retrivex"}
    assert body["scores"]["context_precision"] == 1.0 and body["scores"]["mrr"] == 1.0
    assert body["scores"]["hit_rate"] == 1.0
    assert 0.0 <= body["scores"]["faithfulness"] <= 1.0
    assert body["counts"] == {"ok": 5, "skipped": 0, "error": 0}
    faithful = body["results"][0]
    assert faithful["details"]["provider"] == "fake" and faithful["details"]["claims"] >= 1


async def test_ranking_metrics_use_top_k_and_int_labels(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    chunks = [{"text": f"chunk {i}", "relevance_label": 0} for i in range(5)]
    chunks[2]["relevance_label"] = 3  # an int above 0 is relevant
    body = (
        await client.post(
            f"{E}/run",
            json=payload(
                context_chunks=chunks,
                metrics=["hit_rate", "mrr", "mrr@k", "ndcg@k", "recall@k", "context_precision"],
                top_k=2,
            ),
            headers=headers,
        )
    ).json()
    assert body["scores"]["hit_rate"] == 0.0  # the relevant chunk is rank 3, outside k=2
    assert body["scores"]["mrr"] == pytest.approx(0.3333, abs=1e-4)
    assert body["scores"]["mrr@k"] == 0.0
    assert body["scores"]["ndcg@k"] == 0.0 and body["scores"]["recall@k"] == 0.0
    assert body["scores"]["context_precision"] == pytest.approx(0.3333, abs=1e-4)
    assert body["providers"] == {"llm": None, "embedding": None}  # no model was needed


async def test_skipped_metrics_are_listed_with_a_reason(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    # covers: F-EVL-07  empty answer, missing labels
    body = (
        await client.post(
            f"{E}/run",
            json=payload(
                answer="",
                context_chunks=[{"text": PASTA}, {"text": SPACE, "relevance_label": True}],
                metrics=["faithfulness", "answer_relevancy", "mrr"],
            ),
            headers=headers,
        )
    ).json()
    results = {r["name"]: r for r in body["results"]}
    assert all(r["status"] == "skipped" and r["value"] is None for r in results.values())
    assert "empty" in results["faithfulness"]["reason"]
    assert "1 of 2" in results["mrr"]["reason"]  # partial labels are not coerced to false
    assert body["scores"] == {} and body["counts"] == {"ok": 0, "skipped": 3, "error": 0}


async def test_context_recall(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    ok = await client.post(
        f"{E}/run",
        json=payload(
            ground_truth="Pasta boils in salted water. Quantum chromodynamics governs quarks.",
            metrics=["context_recall"],
        ),
        headers=headers,
    )
    assert ok.status_code == 200
    assert ok.json()["scores"]["context_recall"] == 0.5  # one of two claims is in the context
    for truth in ({}, {"ground_truth": "  "}):
        bad = await client.post(
            f"{E}/run", json=payload(metrics=["context_recall"], **truth), headers=headers
        )
        assert bad.status_code == 422
        assert bad.json()["error"]["code"] == "VALIDATION_ERROR"
        assert "ground_truth" in bad.text


async def test_unknown_metric_and_bad_input_are_422(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    for body in (
        payload(metrics=["bleu"]),
        payload(top_k=0),
        payload(context_chunks=[]),
        payload(context_chunks=[{"text": "x", "relevance_label": "yes"}]),
        payload(unexpected=1),
    ):
        assert (await client.post(f"{E}/run", json=body, headers=headers)).status_code == 422


async def test_a_failing_metric_is_an_error_not_zero(
    client: httpx.AsyncClient, headers: dict[str, str], app: FastAPI
) -> None:
    # covers: F-EVL-07
    app.state.llm = StubLLM(fail=LLMTask.VERIFY_CLAIM)
    resp = await client.post(
        f"{E}/run", json=payload(metrics=["faithfulness", "mrr"]), headers=headers
    )
    assert resp.status_code == 200  # the other metric still reports
    body = resp.json()
    faithful, mrr = body["results"]
    assert faithful["status"] == "error" and faithful["value"] is None
    assert "provider is down" in faithful["reason"]
    assert mrr["status"] == "ok"
    assert "faithfulness" not in body["scores"]
    assert body["counts"] == {"ok": 1, "skipped": 0, "error": 1}


async def test_unconfigured_model_is_503_before_any_call(database_url: str, tmp_path: Path) -> None:
    app = create_app(
        Settings(
            database_url=database_url,
            environment="test",
            upload_dir=str(tmp_path / "u"),
            llm_provider="openai_compat",
        )
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        reg = {"email": "m@example.com", "password": "password-123"}
        await client.post("/api/v1/auth/register", json=reg)
        token = (await client.post("/api/v1/auth/login", json=reg)).json()["access_token"]
        client.cookies.clear()
        h = {"Authorization": f"Bearer {token}"}
        resp = await client.post(f"{E}/run", json=payload(metrics=["faithfulness"]), headers=h)
        assert resp.status_code == 503
        assert resp.json()["error"]["details"]["reason"] == "not_configured"
        # a metric that needs no model still works
        assert (
            await client.post(f"{E}/run", json=payload(metrics=["mrr"]), headers=h)
        ).status_code == 200
    await app.state.engine.dispose()


async def test_unknown_embedding_model_is_503(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await client.post(
        f"{E}/run",
        json=payload(metrics=["answer_relevancy"], embedding_model="nope-model"),
        headers=headers,
    )
    assert resp.status_code == 503
    assert resp.json()["error"]["details"]["reason"] == "unknown_model"


async def test_batch_aggregate_counts_skipped_and_errors(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    items = [
        payload(),  # fully labelled: mrr 1.0
        payload(
            context_chunks=[
                {"text": SPACE, "relevance_label": False},
                {"text": PASTA, "relevance_label": True},
            ]
        ),  # mrr 0.5
        payload(context_chunks=[{"text": PASTA}]),  # unlabelled: skipped
        payload(answer=""),  # labelled: faithfulness skipped
    ]
    resp = await client.post(
        f"{E}/run/batch",
        json={"items": items, "metrics": ["mrr", "faithfulness"]},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [i["index"] for i in body["items"]] == [0, 1, 2, 3]
    agg = {a["metric"]: a for a in body["aggregate"]}
    assert agg["mrr"]["mean"] == pytest.approx((1.0 + 0.5 + 1.0) / 3, abs=1e-4)
    assert agg["mrr"]["counts"] == {"ok": 3, "skipped": 1, "error": 0} and agg["mrr"]["total"] == 4
    assert (
        agg["faithfulness"]["counts"]["skipped"] == 1 and agg["faithfulness"]["counts"]["ok"] == 3
    )
    assert body["items"][2]["results"][0]["status"] == "skipped"
    assert "mrr" not in body["items"][2]["scores"]
    assert body["providers"]["llm"] == "fake"


async def test_batch_with_every_item_skipped_has_a_null_mean(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await client.post(
        f"{E}/run/batch",
        json={"items": [payload(context_chunks=[{"text": PASTA}])], "metrics": ["mrr"]},
        headers=headers,
    )
    (agg,) = resp.json()["aggregate"]
    assert agg["mean"] is None and agg["counts"]["skipped"] == 1


async def test_batch_recall_without_any_ground_truth_is_422_and_limits(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    bad = await client.post(
        f"{E}/run/batch",
        json={"items": [payload()], "metrics": ["context_recall"]},
        headers=headers,
    )
    assert bad.status_code == 422
    partial = await client.post(
        f"{E}/run/batch",
        json={
            "items": [payload(), payload(ground_truth="Pasta boils in salted water.")],
            "metrics": ["context_recall"],
        },
        headers=headers,
    )
    assert partial.status_code == 200
    (agg,) = partial.json()["aggregate"]
    assert agg["counts"] == {"ok": 1, "skipped": 1, "error": 0} and agg["mean"] == 1.0
    assert (
        await client.post(f"{E}/run/batch", json={"items": []}, headers=headers)
    ).status_code == 422


async def test_chunk_quality(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    text = "x" * 511 + "."
    resp = await client.post(
        f"{E}/chunk-quality",
        json={
            "chunks": [
                {"text": "A tidy chunk. It reads well.", "target_size": 28},
                {"text": text.capitalize()},  # 512 characters, target 512, ends with "."
                {"text": "lowercase start and no end"},
                {"text": ""},
            ]
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    first, second, third, empty = body["items"]
    assert first["boundary"]["value"] == 1.0 and first["size"]["value"] == 1.0
    assert second["size"]["value"] == 1.0  # a 512-character chunk with target 512
    assert third["boundary"]["value"] == 0.0 and third["overall"] is not None
    assert empty["boundary"]["value"] == 0.0 and empty["coherence"]["status"] == "skipped"
    assert body["embedding_provider"] == "retrivex"
    assert body["average"]["overall"] is not None
    assert body["coherence_counts"]["ok"] == 3 and body["coherence_counts"]["skipped"] == 1
    off = await client.post(
        f"{E}/chunk-quality",
        json={"chunks": [{"text": "Hi."}], "include_coherence": False},
        headers=headers,
    )
    assert off.json()["items"][0]["coherence"]["status"] == "skipped"
    assert off.json()["embedding_provider"] is None
    assert (
        await client.post(f"{E}/chunk-quality", json={"chunks": []}, headers=headers)
    ).status_code == 422


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("run", payload(metrics=["mrr"])),
        ("run/batch", {"items": [payload()], "metrics": ["mrr"]}),
        ("chunk-quality", {"chunks": [{"text": "Hi."}]}),
    ],
)
async def test_model_routes_are_rate_limited(
    database_url: str, tmp_path: Path, path: str, body: dict[str, Any]
) -> None:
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
        codes = [
            (await client.post(f"{E}/{path}", json=body, headers=h)).status_code for _ in range(3)
        ]
        assert codes == [200, 200, 429]
    await app.state.engine.dispose()
