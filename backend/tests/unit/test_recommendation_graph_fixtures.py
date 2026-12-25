# covers: F-UI-35, F-UI-53
"""The fixtures the frontend's wizard is tested on hold what `choices_from` picks.

`lib/recommendation-graph.ts` builds its graph from a recommendation's `choices`; its own test reads
the same file.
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
