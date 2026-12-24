"""One scan of a graph per request, none of stored data, and a bounded report (review A10-1, A10-2).

covers: F-PIP-08
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from retrivex.clip import MAX_LISTED_ERRORS
from retrivex.config import Settings
from retrivex.cost.estimate import Volume
from retrivex.pipeline import schema
from retrivex.pipeline.build import linear_graph
from retrivex.pipeline.validate import parse_graph, validate_graph
from retrivex.recommend import vocabulary
from retrivex.schemas.pipelines import PipelineCreate, PipelineOut

SETTINGS = Settings(_env_file=None, llm_provider="fake", OPENAI_API_KEY=None, COHERE_API_KEY=None)


def graph() -> dict[str, Any]:
    return linear_graph(retriever={"filters": {"metadata": {"a": [{"b": 1}]}}}).model_dump(
        mode="json"
    )


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    seen: list[Any] = []
    real = schema._unstorable_path

    def counted(data: Any) -> Any:
        seen.append(data)
        return real(data)

    monkeypatch.setattr(schema, "_unstorable_path", counted)
    return seen


def test_a_request_is_scanned_for_unstorable_values_once(scans: list[Any]) -> None:
    body = {"name": "x", **graph()}
    scans.clear()
    PipelineCreate.model_validate(body)
    assert len(scans) == 1


def test_stored_data_is_not_scanned_on_the_way_out(scans: list[Any]) -> None:
    stored = graph()
    scans.clear()
    now = datetime.now(UTC)
    PipelineOut.model_validate(
        {
            "id": uuid.uuid4(),
            "name": "x",
            "description": None,
            "status": "draft",
            "project_id": None,
            "preset_id": None,
            "version": 1,
            "created_at": now,
            "updated_at": now,
            **stored,
        }
    )
    assert scans == []


def test_a_report_lists_a_bounded_number_of_findings() -> None:
    raw = graph()
    raw["nodes"][1]["config"] = {f"k{i}": 0 for i in range(10_000)}
    parsed, issues = parse_graph(raw["nodes"], raw["edges"])
    report = validate_graph(parsed, vocabulary.build(SETTINGS), SETTINGS, Volume(0), issues)
    listed = report.as_dict()
    assert report.valid is False and listed["health"] == "red"
    findings = listed["errors"] + listed["warnings"]
    assert len(findings) == MAX_LISTED_ERRORS + 1
    left_out = len(report.errors) + len(report.warnings) - MAX_LISTED_ERRORS
    assert findings[MAX_LISTED_ERRORS]["code"] == "findings_left_out"
    assert str(left_out) in findings[MAX_LISTED_ERRORS]["message"]
    assert len(json.dumps(listed)) < 10_000
