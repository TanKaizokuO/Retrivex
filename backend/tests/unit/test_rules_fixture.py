# covers: F-UI-38
"""The builder's connection rules are tested against a copy of the server's; this keeps it true."""

import json
from pathlib import Path

from retrivex.pipeline.validate import rules_dict

FIXTURE = Path(__file__).resolve().parents[3] / "frontend/src/test/fixtures/pipeline-rules.json"


def test_frontend_fixture_matches_the_rules() -> None:
    assert json.loads(FIXTURE.read_text()) == rules_dict()
