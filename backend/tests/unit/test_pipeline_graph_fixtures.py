# covers: F-PIP-08
"""The frontend's graph builder (`lib/pipeline-graph.ts`) builds what `linear_graph` builds.

Its own test holds it to the fixtures read here; the integration test posts them to the API.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from retrivex.pipeline.build import linear_graph
from retrivex.schemas.pipelines import PipelineCreate

FIXTURES: dict[str, dict[str, Any]] = json.loads(
    (
        Path(__file__).resolve().parents[3] / "frontend/src/lib/pipeline-graph.fixtures.json"
    ).read_text(encoding="utf-8")
)


@pytest.mark.parametrize("name", FIXTURES)
def test_the_frontend_graph_is_the_linear_graph(name: str) -> None:
    case = FIXTURES[name]
    arguments = dict(case["input"])
    if "reranker" in arguments and arguments["reranker"] is None:
        arguments["reranker"] = False
    expected = linear_graph(**arguments).model_dump(mode="json")
    sent = case["graph"]

    assert PipelineCreate(name=name, **sent).graph().model_dump(mode="json") == expected
    for node, built in zip(sent["nodes"], expected["nodes"], strict=True):
        assert (node["id"], node["type"], node["position"]) == (
            built["id"],
            built["type"],
            built["position"],
        )
        assert node["config"].keys() <= built["config"].keys()
