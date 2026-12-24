"""A report says who wrote the labels it was measured against (round R6c).

covers: F-EVL-10, X-BEN-01
"""

from __future__ import annotations

from pathlib import Path

import pytest

from retrivex.bench import report
from retrivex.bench.sweep import SweepRun, SweepSpec

SPEC = SweepSpec.model_validate(
    {
        "name": "t",
        "chunkers": [{"method": "recursive"}],
        "retrievers": [{"name": "keyword"}],
        "rerankers": ["none"],
    }
)
BACKEND = Path(__file__).resolve().parents[2]


def _document(golden: str, curated: int, synthetic: int) -> dict:  # type: ignore[type-arg]
    total = curated + synthetic
    run = SweepRun(
        spec=SPEC,
        configs=[],
        documents=["a.txt"],
        corpus_chars=1,
        golden_counts={
            "total": total,
            "answerable": total,
            "unanswerable": 0,
            "curated": curated,
            "synthetic": synthetic,
        },
        providers={"embedding": {}, "llm": {"provider": "fake", "model": "fake"}},
    )
    return report.build_document(run, corpus="project: mine", golden=golden, sha="abc")


@pytest.mark.parametrize(
    ("curated", "synthetic", "expected"),
    [
        (3, 0, "user-supplied"),
        (0, 3, "machine-generated from the documents (synthetic, not human labels)"),
        (2, 1, "partly user-supplied, partly machine-generated (synthetic)"),
    ],
)
def test_a_users_dataset_is_not_called_agent_curated(
    curated: int, synthetic: int, expected: str
) -> None:
    document = _document("dataset: my questions", curated, synthetic)
    assert document["environment"]["label_source"] == expected
    assert f"Labels are {expected}." in report.render_markdown(document)


def test_the_committed_golden_set_keeps_its_label() -> None:
    document = _document("acme.jsonl", 80, 0)
    assert document["environment"]["label_source"] == "agent-curated (not human labels)"
