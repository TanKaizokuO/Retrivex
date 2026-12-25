# covers: F-PIP-08
"""`POST /pipelines` accepts every graph the frontend's builder makes (its committed fixtures)."""

import httpx
from tests.unit.test_pipeline_graph_fixtures import FIXTURES

from retrivex.pipeline.build import linear_graph


async def test_the_frontend_graphs_are_saved(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    for name, case in FIXTURES.items():
        response = await client.post(
            "/api/v1/pipelines", json={"name": name, **case["graph"]}, headers=headers
        )
        assert response.status_code == 201, response.text
        arguments = dict(case["input"])
        if "reranker" in arguments and arguments["reranker"] is None:
            arguments["reranker"] = False
        expected = linear_graph(**arguments).model_dump(mode="json")
        stored = response.json()
        assert {key: stored[key] for key in expected} == expected
