"""Item scoring and aggregation of stored evaluation runs; config and summary schemas.

covers: F-EVL-09, F-EVL-03, F-EVL-04, F-EVL-06, X-BEN-03
"""

import json
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError

from retrivex.api import bench as bench_api
from retrivex.bench.golden import GoldenItem, Span
from retrivex.evaluation import runner
from retrivex.retrieval.base import RetrievedChunk
from retrivex.schemas.evaluations import EvaluationConfig, EvaluationCreate

DOC = uuid.UUID(int=1)
OTHER = uuid.UUID(int=2)
QUOTE = "The server listens on port 7420 by default"
ROOT = Path(__file__).resolve().parents[3]


def chunk(n: int, start: int, end: int, doc: uuid.UUID = DOC, score: float = 1.0) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid.UUID(int=100 + n),
        document_id=doc,
        text="",
        start_char=start,
        end_char=end,
        metadata={},
        score=score,
    )


def item(spans: list[Span] | None = None, *, evidence: bool = True) -> GoldenItem:
    return GoldenItem(
        id="q",
        group="g",
        question="Which port?",
        evidence=[QUOTE] if evidence else [],
        doc="a.md" if evidence else None,
        spans=spans or [],
    )


SPAN = [Span(doc="a.md", start=100, end=200)]
NAMES = {DOC: "a.md", OTHER: "b.md"}


def test_first_hit_at_rank_three_has_worked_scores() -> None:
    # relevant = overlap >= 50 chars of the 100-char span: only the third chunk
    ranking = [chunk(1, 0, 90), chunk(2, 300, 400), chunk(3, 90, 200), chunk(4, 500, 600)]
    score = runner.score_retrieval(item(SPAN), ranking, NAMES, relevant_in_index=1)
    assert score.relevant_ranks == [3]
    s = score.scores
    assert (s["hit@1"], s["hit@3"], s["hit@5"]) == (0.0, 1.0, 1.0)
    assert s["mrr@10"] == pytest.approx(0.3333, abs=1e-4)
    assert s["ndcg@10"] == pytest.approx(0.5, abs=1e-4)  # 1 / log2(4), ideal 1.0
    assert s["recall@5"] == 1.0
    assert s["context_precision"] == pytest.approx(0.3333, abs=1e-4)
    assert score.info["reachable"] is True and score.info["top1_score"] == 1.0


def test_a_chunk_of_another_document_is_never_relevant() -> None:
    score = runner.score_retrieval(item(SPAN), [chunk(1, 100, 200, OTHER)], NAMES, 1)
    assert score.relevant_ranks == [] and score.scores["hit@5"] == 0.0
    assert score.scores["mrr@10"] == 0.0 and score.scores["ndcg@10"] == 0.0


def test_an_unreachable_item_scores_zero_and_says_so() -> None:
    score = runner.score_retrieval(item(SPAN), [chunk(1, 0, 50)], NAMES, relevant_in_index=0)
    assert score.scores["ndcg@10"] == 0.0 and score.info["reachable"] is False


def test_unanswerable_items_have_no_retrieval_scores() -> None:
    score = runner.score_retrieval(item(evidence=False), [chunk(1, 0, 50, score=0.42)], NAMES, 0)
    assert score.scores == {} and score.relevant_ranks == []
    assert score.info == {"answerable": False, "top1_score": 0.42}


def test_an_item_without_resolved_spans_is_skipped_not_zero() -> None:
    score = runner.score_retrieval(item(), [chunk(1, 0, 50)], NAMES, 0)
    assert score.scores == {} and score.info["retrieval"] == "skipped"


def test_empty_ranking_scores_zero() -> None:
    score = runner.score_retrieval(item(SPAN), [], NAMES, 1)
    assert score.scores["hit@10"] == 0.0 and score.info["top1_score"] == 0.0


def test_aggregate_averages_only_the_rows_that_have_a_score() -> None:
    rows = [{"a": 1.0, "b": 0.5}, {"a": 0.0}, {"a": 0.5, "b": 1.0}]
    assert runner.aggregate(rows) == {"a": 0.5, "b": 0.75}
    assert runner.aggregate([]) == {}


def test_delta_is_comparison_minus_primary_for_shared_scores() -> None:
    assert runner.delta({"a": 0.5, "b": 1.0}, {"a": 0.75, "c": 3.0}) == {"a": 0.25}


def test_config_accepts_camel_case_and_defaults_to_retrieval_only() -> None:
    cfg = EvaluationConfig.model_validate({"retrieval": {"topK": 3}})
    assert cfg.retrieval.top_k == 3 and cfg.generation is None and cfg.judge is False
    with pytest.raises(ValidationError, match="generation"):
        EvaluationConfig.model_validate({"judge": True})
    with pytest.raises(ValidationError):
        EvaluationConfig.model_validate({"unknown": 1})
    assert EvaluationConfig.model_validate({"generation": {}, "judge": True}).judge is True


def test_create_request_rules() -> None:
    ids = {"project_id": str(uuid.uuid4()), "dataset_id": str(uuid.uuid4())}
    assert EvaluationCreate.model_validate({**ids, "name": "x" * 255})
    with pytest.raises(ValidationError):
        EvaluationCreate.model_validate({**ids, "name": "x" * 256})
    with pytest.raises(ValidationError):
        EvaluationCreate.model_validate({**ids, "extra": 1})
    with pytest.raises(ValidationError):
        EvaluationCreate.model_validate({"dataset_id": ids["dataset_id"]})


def test_summary_of_the_committed_results() -> None:
    document = json.loads((ROOT / "bench/results/default/results.json").read_text())
    out = bench_api.summarise(document)
    ok = [c for c in document["configs"] if c["status"] == "ok"]
    assert out.cells == len(document["configs"]) and out.failed_cells == len(
        document["configs"]
    ) - len(ok)
    assert out.best is not None and out.configs[0].id == out.best.id
    assert [c.metrics["mrr@10"] for c in out.configs[: len(ok)]] == sorted(
        (c["metrics"]["mrr@10"] for c in ok), reverse=True
    )
    assert out.environment["label_source"].startswith("agent-curated")
