"""Benchmark sweep harness: spec, scoring, determinism, caching, report and CLI.

covers: X-BEN-03, F-EVL-10
"""

import asyncio
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from retrivex.bench import report
from retrivex.bench.config import (
    RerankerSpec,
    RetrieverSpec,
    SweepError,
    SweepSpec,
    chunker_label,
    load_sweep,
)
from retrivex.bench.golden import load_corpus, load_golden
from retrivex.bench.sweep import (
    EmbeddingCache,
    SweepRun,
    golden_counts,
    item_metrics,
    percentile,
    prepare_items,
    run_sweep,
)
from retrivex.chunking.base import ChunkConfig
from retrivex.cli import app as cli_app
from retrivex.errors import AppError
from retrivex.usage import cap_reached

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "samples" / "corpus"
GOLDEN = ROOT / "samples" / "golden" / "acme.jsonl"
DEFAULT_SWEEP = ROOT / "bench" / "sweeps" / "default.json"
TINY_DOCS = ["faq.txt", "data_retention_policy.txt"]


def tiny_spec(**changes: Any) -> SweepSpec:
    data: dict[str, Any] = {
        "name": "tiny",
        "chunkers": [
            {"method": "fixed", "chunk_size": 400, "overlap": 40},
            {"method": "recursive", "chunk_size": 800, "overlap": 80},
        ],
        "retrievers": [{"name": "semantic"}, {"name": "keyword"}],
        "rerankers": ["none"],
        "documents": TINY_DOCS,
    }
    data.update(changes)
    return SweepSpec.model_validate(data)


@pytest.fixture(scope="module")
def corpus() -> list[Any]:
    return load_corpus(CORPUS)


@pytest.fixture(scope="module")
def golden() -> list[Any]:
    return load_golden(GOLDEN)


def run(spec: SweepSpec, corpus: list[Any], golden: list[Any], **kwargs: Any) -> SweepRun:
    docs, items = prepare_items(spec, corpus, golden)
    return asyncio.run(run_sweep(spec, docs, items, **kwargs))


@pytest.fixture(scope="module")
def tiny_run(corpus: list[Any], golden: list[Any]) -> SweepRun:
    return run(tiny_spec(), corpus, golden)


def document(sweep: SweepRun) -> dict[str, Any]:
    return report.build_document(sweep, corpus="corpus", golden="golden.jsonl", sha="abc1234")


# -- spec ---------------------------------------------------------------------------------------


def test_default_sweep_is_72_cells_with_unique_ids() -> None:
    spec = load_sweep(DEFAULT_SWEEP)
    cells = list(spec.configs())
    assert spec.size == len(cells) == 72
    assert len({c.config_id for c in cells}) == 72
    assert [chunker_label(c) for c in spec.chunkers] == [
        "fixed-512/50",
        "recursive-512/50",
        "recursive-1024/100",
        "sentence-512",
        "heading_based-1024",
        "semantic-512",
    ]
    assert [r.name for r in spec.rerankers] == ["none", "bm25", "llm_pointwise"]
    assert spec.retrievers[2].label == "hybrid(a=0.7)"


def test_config_id_is_stable_and_readable() -> None:
    cell = next(iter(tiny_spec().configs()))
    assert cell.config_id == next(iter(tiny_spec().configs())).config_id
    assert len(cell.config_id) == 8
    assert cell.label == "fixed-400/40 · retrivex-hash-384 · semantic · none"


def test_spec_validation_names_the_problem(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="duplicate"):
        tiny_spec(retrievers=[{"name": "keyword"}, {"name": "keyword"}])
    with pytest.raises(ValueError, match="unknown retriever parameters"):
        RetrieverSpec(name="hybrid", params={"alfa": 0.5})
    with pytest.raises(ValueError, match="k values"):
        tiny_spec(k_values=[0])
    assert RerankerSpec.model_validate(None).name == "none"
    missing = tmp_path / "missing.json"
    with pytest.raises(SweepError, match=r"missing\.json"):
        load_sweep(missing)
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(SweepError, match="not valid JSON"):
        load_sweep(bad)


def test_prepare_items_filters_and_resolves(corpus: list[Any], golden: list[Any]) -> None:
    docs, items = prepare_items(tiny_spec(), corpus, golden)
    assert sorted(d.name for d in docs) == sorted(TINY_DOCS)
    assert all(i.doc in (*TINY_DOCS, None) for i in items)
    assert all(i.spans for i in items if i.answerable)
    counts = golden_counts(items)
    assert counts["answerable"] + counts["unanswerable"] == counts["total"] == len(items)
    assert counts["unanswerable"] == 5  # kept: they are scored apart, whatever the document filter
    _, grouped = prepare_items(tiny_spec(groups=["policy"]), corpus, golden)
    assert {i.group for i in grouped} == {"policy"}
    with pytest.raises(SweepError, match="not in the corpus"):
        prepare_items(tiny_spec(documents=["nope.txt"]), corpus, golden)


# -- scoring ------------------------------------------------------------------------------------


def test_item_metrics_worked_example() -> None:
    # relevant at ranks 2 and 4; three relevant chunks exist in the index
    labels = [False, True, False, True, False]
    m = item_metrics(labels, relevant_chunks=3, k_values=[1, 3, 5])
    assert (m["hit@1"], m["hit@3"], m["hit@5"]) == (0.0, 1.0, 1.0)
    assert m["mrr@10"] == pytest.approx(0.5)
    dcg = 1 / 1.5849625007211562 + 1 / 2.321928094887362  # ranks 2 and 4
    ideal = 1 + 1 / 1.5849625007211562 + 0.5  # three relevant chunks at ranks 1-3
    assert m["ndcg@10"] == pytest.approx(dcg / ideal)


def test_item_metrics_unreachable_item_is_zero() -> None:
    m = item_metrics([False] * 5, relevant_chunks=0, k_values=[1, 5])
    assert m == {"hit@1": 0.0, "hit@5": 0.0, "mrr@10": 0.0, "ndcg@10": 0.0}


def test_percentile_nearest_rank() -> None:
    values = [10.0, 20.0, 30.0, 40.0]
    assert percentile(values, 50) == 20.0
    assert percentile(values, 95) == 40.0
    assert percentile([], 50) == 0.0


# -- the sweep ----------------------------------------------------------------------------------


def test_tiny_sweep_scores_every_cell(tiny_run: SweepRun) -> None:
    assert len(tiny_run.configs) == 4
    for cell in tiny_run.configs:
        assert cell.status == "ok", cell.error
        m = cell.metrics
        assert all(0.0 <= v <= 1.0 for v in m.values())
        assert m["hit@1"] <= m["hit@3"] <= m["hit@5"] <= m["hit@10"]
        assert m["mrr@10"] <= m["hit@10"]
        assert m["hit@1"] <= m["mrr@10"]
        assert cell.chunks["count"] > 0
        assert cell.latency_ms["p50"] <= cell.latency_ms["p95"]
        assert cell.cost["ingest_usd"] == 0.0  # the hash embedder is free
        assert cell.quality["failed_queries"] == 0


def test_unanswerable_items_are_scored_apart(tiny_run: SweepRun) -> None:
    for cell in tiny_run.configs:
        assert cell.unanswerable["count"] == 5
        assert cell.unanswerable["top1_score_mean"] is not None
        assert cell.quality["answerable_items"] == tiny_run.golden_counts["answerable"]


def test_distinct_strategies_give_distinct_rows(tiny_run: SweepRun) -> None:
    """F-EVL-10: the strategies are real retrievers, not one mock reported twice."""
    by_label = {c.label: c for c in tiny_run.configs}
    semantic = by_label["fixed-400/40 · retrivex-hash-384 · semantic · none"]
    keyword = by_label["fixed-400/40 · retrivex-hash-384 · keyword · none"]
    assert semantic.metrics != keyword.metrics


def test_two_runs_have_identical_metrics(
    tiny_run: SweepRun, corpus: list[Any], golden: list[Any]
) -> None:
    second = run(tiny_spec(), corpus, golden)
    first_doc, second_doc = document(tiny_run), document(second)
    assert report.deterministic_view(first_doc) == report.deterministic_view(second_doc)


def test_reranker_and_llm_cells_run_offline(corpus: list[Any], golden: list[Any]) -> None:
    spec = tiny_spec(
        chunkers=[{"method": "recursive", "chunk_size": 800, "overlap": 80}],
        retrievers=[{"name": "hybrid", "params": {"alpha": 0.7}}, {"name": "mmr"}],
        rerankers=["none", "bm25", "llm_pointwise"],
    )
    sweep = run(spec, corpus, golden)
    assert [c.status for c in sweep.configs] == ["ok"] * 6
    assert sweep.providers["llm"]["provider"] == "fake"
    plain, lexical = sweep.configs[0], sweep.configs[1]
    assert plain.reranker["name"] == "none" and lexical.reranker["name"] == "bm25"
    assert plain.cost["per_query_usd"] < lexical.cost["per_query_usd"]


def test_unavailable_embedding_model_fails_its_cells_explicitly(
    corpus: list[Any], golden: list[Any]
) -> None:
    spec = tiny_spec(embedding_models=["text-embedding-3-small"])
    sweep = run(spec, corpus, golden)
    assert len(sweep.configs) == 4
    assert all(c.status == "failed" and "unavailable" in (c.error or "") for c in sweep.configs)
    assert document(sweep)["environment"]["embedding_providers"] == {"text-embedding-3-small": None}


def test_unknown_reranker_fails_the_cell(corpus: list[Any], golden: list[Any]) -> None:
    sweep = run(tiny_spec(rerankers=["no_such_reranker"]), corpus, golden)
    assert all(c.status == "failed" and c.error for c in sweep.configs)


def test_embedding_cache_reuses_vectors_across_runs(
    tmp_path: Path, corpus: list[Any], golden: list[Any]
) -> None:
    cache = EmbeddingCache(tmp_path / ".cache")
    first = run(tiny_spec(), corpus, golden, cache=cache)
    assert first.cache_misses > 0 and (tmp_path / ".cache" / "retrivex-hash-384.npz").is_file()
    cache_again = EmbeddingCache(tmp_path / ".cache")
    second = run(tiny_spec(), corpus, golden, cache=cache_again)
    assert second.cache_misses == 0 and second.cache_hits > 0
    assert report.deterministic_view(document(first)) == report.deterministic_view(document(second))


def test_cached_vectors_are_keyed_by_text_and_model(tmp_path: Path) -> None:
    from retrivex.providers.embeddings.base import get_embedder

    cache = EmbeddingCache(tmp_path)
    small = get_embedder("retrivex-hash-384")
    vectors = asyncio.run(cache.embed_documents(small, ["alpha beta", "alpha beta", "gamma"]))
    assert vectors[0] == vectors[1] != vectors[2]
    assert cache.misses == 2 and cache.hits == 1  # the duplicate text is embedded once
    wide = get_embedder("retrivex-hash-768")
    asyncio.run(cache.embed_documents(wide, ["alpha beta"]))
    assert cache.misses == 3  # another model never reuses it
    cache.save()
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "retrivex-hash-384.npz",
        "retrivex-hash-768.npz",
    ]


def test_sweep_uses_the_api_retrieval_code(
    corpus: list[Any], golden: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cells go through `retrieval.registry.get_strategy` (the code the API calls)."""
    from retrivex.retrieval import registry

    seen: list[str] = []
    real = registry.get_strategy

    def spy(name: str) -> Any:
        seen.append(name)
        return real(name)

    monkeypatch.setattr(registry, "get_strategy", spy)
    run(tiny_spec(retrievers=[{"name": "keyword"}], chunkers=[{"method": "fixed"}]), corpus, golden)
    assert "keyword" in seen


def test_chunk_ids_follow_the_seed() -> None:
    from retrivex.bench.sweep import NAMESPACE

    assert uuid.uuid5(NAMESPACE, "42:chunk:a:0") != uuid.uuid5(NAMESPACE, "43:chunk:a:0")


# -- report -------------------------------------------------------------------------------------


def cell(cell_id: str, mrr: float, cost: float | None, status: str = "ok") -> dict[str, Any]:
    return {
        "id": cell_id,
        "label": cell_id,
        "status": status,
        "metrics": {"mrr@10": mrr, "ndcg@10": mrr},
        "cost": {"total_usd": cost},
    }


def test_pareto_front_drops_dominated_and_unpriced_cells() -> None:
    cells = [
        cell("cheap", 0.5, 0.0),
        cell("best", 0.9, 1.0),
        cell("dominated", 0.6, 1.0),  # worse than best at the same cost... and costlier than cheap
        cell("mid", 0.7, 0.5),
        cell("unpriced", 0.99, None),
        cell("failed", 0.99, 0.0, status="failed"),
    ]
    assert [c["id"] for c in report.pareto_front(cells)] == ["cheap", "mid", "best"]
    assert [c["id"] for c in report.ranked(cells)][:2] == ["unpriced", "best"]


def test_report_files_document_and_markdown(tiny_run: SweepRun, tmp_path: Path) -> None:
    doc = document(tiny_run)
    assert doc["schema_version"] == 1
    env = doc["environment"]
    assert env["llm_provider"] == "fake" and env["git_sha"] == "abc1234"
    assert env["embedding_providers"] == {"retrivex-hash-384": "retrivex"}
    assert env["golden_counts"]["unanswerable"] == 5 and env["golden_counts"]["curated"] > 0
    json_path, md_path = report.write_report(doc, tmp_path / "out")
    assert json.loads(json_path.read_text(encoding="utf-8")) == doc
    text = md_path.read_text(encoding="utf-8")
    for needle in ("Results sorted by MRR@10", "Best per metric", "Pareto front", "agent-curated"):
        assert needle in text
    mrr_column = [
        float(line.split("|")[10])
        for line in text.splitlines()
        if line.startswith("| ") and line.split("|")[1].strip().isdigit()
    ]
    assert mrr_column == sorted(mrr_column, reverse=True) and len(mrr_column) == 4


# -- CLI ----------------------------------------------------------------------------------------


def cli_args(spec_path: Path, out: Path) -> list[str]:
    return ["bench", "run", "--sweep", str(spec_path), "--out", str(out), "--corpus", str(CORPUS)]


def test_cli_run_writes_both_files(tmp_path: Path) -> None:
    spec_path = tmp_path / "tiny.json"
    spec_path.write_text(json.dumps(tiny_spec().model_dump(mode="json")), encoding="utf-8")
    out = tmp_path / "results" / "tiny"
    result = CliRunner().invoke(
        cli_app,
        [*cli_args(spec_path, out), "--golden", str(GOLDEN), "--quiet"],
    )
    assert result.exit_code == 0, result.output
    assert (out / "results.json").is_file() and (out / "results.md").is_file()
    assert (tmp_path / "results" / ".cache" / "retrivex-hash-384.npz").is_file()


def test_cli_reports_a_missing_dataset_with_its_path(tmp_path: Path) -> None:
    """F-EVL-10 scenario 1: a missing dataset names the path and exits with an error."""
    spec_path = tmp_path / "tiny.json"
    spec_path.write_text(json.dumps(tiny_spec().model_dump(mode="json")), encoding="utf-8")
    missing = tmp_path / "no_such_golden.jsonl"
    result = CliRunner().invoke(
        cli_app,
        [*cli_args(spec_path, tmp_path / "o"), "--golden", str(missing)],
    )
    assert result.exit_code == 1
    assert "no_such_golden.jsonl" in result.output
    assert not (tmp_path / "o").exists()


def test_chunker_label_variants() -> None:
    assert chunker_label(ChunkConfig(method="fixed")) == "fixed-512/50"
    assert chunker_label(ChunkConfig(method="sentence")) == "sentence-512"
    assert (
        chunker_label(ChunkConfig(method="contextual", base_method="recursive"))
        == "contextual(recursive)-512/50"
    )


def test_a_reranked_sweep_needs_candidates_for_the_whole_depth() -> None:
    """Fewer candidates than `depth` turns a reranked hit@10 into hit@5 (review A5-7)."""
    with pytest.raises(ValueError, match="candidates"):
        tiny_spec(rerankers=["none", "bm25"], candidates=5)
    with pytest.raises(ValueError, match="candidates"):
        tiny_spec(rerankers=["bm25"], k_values=[25])
    assert tiny_spec(rerankers=["bm25"], candidates=10).candidates == 10
    assert tiny_spec(rerankers=["none"], candidates=5).candidates == 5


# -- a spending limit stops the sweep, it is not a failed cell -------------------------------------


class _CappedCache(EmbeddingCache):
    """The daily cap runs out while the first index is embedded."""

    async def embed_documents(self, embedder: Any, texts: Any) -> list[list[float]]:
        raise cap_reached(2, 2, datetime(2026, 3, 1, tzinfo=UTC))


def test_a_cap_reached_while_indexing_stops_the_sweep(corpus: list[Any], golden: list[Any]) -> None:
    with pytest.raises(AppError) as caught:
        run(tiny_spec(), corpus, golden, cache=_CappedCache())
    assert caught.value.details["reason"] == "daily_model_call_cap"


def test_a_cell_records_the_providers_that_scored_it(corpus: list[Any], golden: list[Any]) -> None:
    """Review F4: the stub mark is decided by these, not by the label."""
    spec = tiny_spec(
        chunkers=[{"method": "recursive", "chunk_size": 800, "overlap": 80}],
        retrievers=[{"name": "hybrid"}],
        rerankers=[
            "none",
            "bm25",
            "cascade",
            {"name": "lost_in_middle", "parameters": {"pre_reranker": "llm_pointwise"}},
        ],
    )
    sweep = run(spec, corpus, golden)
    assert [c.status for c in sweep.configs] == ["ok"] * 4
    scored = [c.scored_by for c in sweep.configs]
    assert scored == [[], ["retrivex"], ["fake"], ["fake"]]
    cascade = sweep.configs[2]
    assert "llm_" not in cascade.label
    assert document(sweep)["configs"][2]["scored_by"] == ["fake"]
