# covers: F-UI-35, F-UI-53
"""The frontend's wizard (`lib/recommendation-graph.ts`) picks what `choices_from` picks.

The recommend route does not return `choices`, so the frontend derives them. Its own test holds it
to the fixtures read here.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from retrivex.recommend.choices import choices_from

FIXTURES: dict[str, dict[str, Any]] = json.loads(
    (
        Path(__file__).resolve().parents[3] / "frontend/src/lib/recommendation-graph.fixtures.json"
    ).read_text(encoding="utf-8")
)


@pytest.mark.parametrize("name", FIXTURES)
def test_the_fixture_is_what_the_server_picks(name: str) -> None:
    case = FIXTURES[name]
    assert choices_from(case["recommendation"]) == case["choices"]
