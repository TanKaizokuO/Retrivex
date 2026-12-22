"""Recommender calibration, contextual A/B, measured prior and the benchmark report (P22).

# covers: X-BEN-04, X-BEN-05, F-REC-06
"""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from retrivex.bench import calibrate, report
from retrivex.bench.cli import app
from retrivex.bench.config import SweepSpec, load_sweep
from retrivex.bench.golden import load_corpus, load_golden
from retrivex.bench.sweep import prepare_items, run_sweep
from retrivex.recommend import confidence, engine, vocabulary
from retrivex.schemas.recommend import RecommendationOut

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "samples" / "corpus"
GOLDEN = ROOT / "samples" / "golden" / "acme.jsonl"
GRID = load_sweep(ROOT / "bench" / "sweeps" / "default.json")
AB = load_sweep(ROOT / "bench" / "sweeps" / "contextual_ab.json")


def primaries(
    method: str = "recursive",
    size: int = 512,
    overlap: int = 50,
    retrieval: str = "hybrid",
    reranking: str = "flashrank",
) -> dict[str, Any]:
    chunking = {"method": method, "chunk_size": size, "overlap": overlap}
    if method == "contextual":
        chunking["base_method"] = "recursive"
    return confidence.primary_config(
        chunking, {"strategy": retrieval}, {"method": reranking}, "retrivex-hash-384"
    )


def small_grid(**update: Any) -> SweepSpec:
    data = GRID.model_dump(mode="json")
    data.update(
        chunkers=data["chunkers"][1:3],
        retrievers=[{"name": "keyword"}, {"name": "hybrid", "params": {"alpha": 0.7}}],
        rerankers=["none", "bm25"],
        **update,
    )
    return SweepSpec.model_validate(data)


# -- mapping to the grid -------------------------------------------------------------------------


def test_exact_cell_has_no_mismatch_and_flashrank_is_bm25() -> None:
    match = calibrate.map_to_grid(primaries(), GRID)
    assert match.exact and match.mismatches == []
    assert match.cell.reranker.name == "bm25"
    assert match.cell.config_id in {c.config_id for c in GRID.configs()}


@pytest.mark.parametrize(
    ("method", "size", "overlap", "expected"),
    [
        ("recursive", 900, 100, ("recursive", 1024, 100)),
        ("heading_based", 600, 75, ("heading_based", 1024, 100)),
        ("code_aware", 400, 0, ("recursive", 512, 50)),
        ("sentence_window", 512, 50, ("sentence", 512, 50)),
        ("contextual", 512, 50, ("recursive", 512, 50)),
        ("semantic", 512, 80, ("semantic", 512, 50)),
    ],
)
def test_chunking_maps_to_family_then_size_and_is_recorded(
    method: str, size: int, overlap: int, expected: tuple[str, int, int]
) -> None:
    match = calibrate.map_to_grid(primaries(method, size, overlap), GRID)
    chunker = match.cell.chunker
    assert (chunker.method, chunker.chunk_size, chunker.overlap) == expected
    assert [m["stage"] for m in match.mismatches] == ["chunking"]
    assert not match.exact


def test_retriever_and_reranker_outside_the_grid_are_recorded() -> None:
    match = calibrate.map_to_grid(primaries(retrieval="parent_document", reranking="cascade"), GRID)
    assert match.cell.retriever.name == "hybrid"
    assert match.cell.reranker.name == "llm_pointwise"
    assert [m["stage"] for m in match.mismatches] == ["retrieval", "reranking"]


# -- ranking -------------------------------------------------------------------------------------


def cell(cid: str, mrr: float) -> dict[str, Any]:
    return {
        "id": cid,
        "label": cid,
        "status": "ok",
        "metrics": {"mrr@10": mrr, "ndcg@10": mrr},
    }


def test_ties_share_the_better_rank_and_are_counted() -> None:
    cells = [cell("a", 1.0), cell("b", 0.8), cell("c", 0.8), cell("d", 0.5), cell("e", 0.4)]
    result = calibrate.rank_cell(cells, "c")
    assert (result["rank"], result["rank_worst_of_ties"], result["tied_with_recommended"]) == (
        2,
        3,
        1,
    )
    assert result["regret"] == pytest.approx(0.2)
    assert not result["top1"] and result["top3"]
    assert result["chance_top1"] == pytest.approx(1 / 5)
    assert result["chance_top3"] == pytest.approx(3 / 5)
    assert result["mean_regret_of_grid"] == pytest.approx(1.0 - 3.5 / 5)


def test_aggregate_separates_tied_from_unique_best() -> None:
    cells = [cell("a", 1.0), cell("b", 1.0), cell("c", 0.0)]
    tied = calibrate.rank_cell(cells, "a")
    worst = calibrate.rank_cell(cells, "c")
    summary = calibrate.aggregate([tied, worst])
    assert (summary["top1"], summary["top1_unique"], summary["top3"]) == (1, 0, 2)
    assert summary["mean_regret"] == pytest.approx(0.5)


# -- recall@k, the A/B comparison ----------------------------------------------------------------


async def test_sweep_reports_the_extra_recall_depth() -> None:
    docs = load_corpus(CORPUS)
    spec = small_grid(recall_ks=[20], groups=["code"])
    selected, items = prepare_items(spec, docs, load_golden(GOLDEN))
    run = await run_sweep(spec, selected, items, settings=calibrate.offline_settings())
    for result in run.configs:
        assert result.metrics["recall@20"] >= result.metrics["recall@5"]
    assert spec.depth == 20


def ab_cell(method: str, recall20: float) -> dict[str, Any]:
    metrics = {"recall@20": recall20, "recall@5": 0.5, "mrr@10": 0.5}
    return {
        "label": method,
        "status": "ok",
        "chunker": {"method": method, "chunk_size": 512, "overlap": 50},
        "retriever": {"name": "keyword", "params": {}},
        "reranker": {"name": "none", "model": None, "parameters": {}},
        "metrics": metrics,
        "per_group": {"code": {"items": 10.0, **metrics}},
        "chunks": {"count": 50},
        "quality": {"answerable_items": 10},
    }


@pytest.mark.parametrize(
    ("plain", "contextual", "reduction"), [(0.8, 0.9, 0.5), (0.9, 0.8, -1.0), (1.0, 0.9, None)]
)
def test_relative_failure_reduction(
    plain: float, contextual: float, reduction: float | None
) -> None:
    arms = calibrate.compare_contextual(
        [ab_cell("recursive", plain), ab_cell("contextual", contextual)]
    )["arms"]
    assert len(arms) == 1
    assert arms[0]["relative_reduction"] == (
        None if reduction is None else pytest.approx(reduction)
    )
    assert arms[0]["baseline"]["missed_items@20"] == pytest.approx((1 - plain) * 10)


async def test_ab_uses_deterministic_context_and_says_when_it_cannot_discriminate() -> None:
    docs = load_corpus(CORPUS)
    document = await calibrate.run_ab(AB, docs, load_golden(GOLDEN), corpus="c", golden="g")
    comparison = document["comparison"]
    assert set(comparison["context_sources"]) == {"deterministic"}
    assert len(comparison["arms"]) == 6
    weak = sum(
        a["baseline"]["missed_items@20"] < report.MIN_MISSED_ITEMS for a in comparison["arms"]
    )
    text = "\n".join(report.ab_tables(document))
    assert ("cannot discriminate" in text) == (weak > 0)
    assert text.count(" † |") == weak
    assert "49%" in text and "not a replication" in text


# -- offline ------------------------------------------------------------------------------------


def test_offline_settings_ignore_configured_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("RETRIVEX_LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("RETRIVEX_LLM_API_KEY", "sk-test")
    monkeypatch.setenv("RETRIVEX_DEFAULT_EMBEDDING_MODEL", "text-embedding-3-small")
    settings = calibrate.offline_settings()
    assert settings.llm_provider == "fake"
    assert settings.openai_api_key is None and settings.llm_api_key is None
    assert settings.default_embedding_model == "retrivex-hash-384"


# -- calibration and the measured prior ----------------------------------------------------------


async def calibration_document(spec: SweepSpec) -> dict[str, Any]:
    return await calibrate.run_calibration(
        spec, load_corpus(CORPUS), load_golden(GOLDEN), corpus="corpus", golden="acme.jsonl"
    )


async def test_measured_is_attached_only_to_the_calibrated_content_and_config(
    tmp_path: Path,
) -> None:
    document = await calibration_document(small_grid(groups=["policy"]))
    group = document["groups"][0]
    assert document["summary"]["groups"] == 1
    assert group["result"]["cells"] == len(group["cells"]) == 8

    path = tmp_path / "calibration" / "results.json"
    path.parent.mkdir()
    path.write_text(json.dumps(document), encoding="utf-8")
    settings = calibrate.offline_settings().model_copy(
        update={"bench_results_dir": str(tmp_path / "default")}
    )
    vocab = vocabulary.build(settings)
    docs = [d for d in load_corpus(CORPUS) if d.group == "policy"]
    analysis = calibrate.analysis_report.analyze_corpus(
        [calibrate.analysis_report.Source(d.name, d.text) for d in docs], vocabulary=vocab
    )
    measured = analysis["pipeline_recommendation"]["measured"]
    assert measured["group"] == "policy"
    exact = group["recommended_result"]
    assert (measured["rank"], measured["cells"]) == (exact["rank"], exact["cells"])
    assert measured["regret"] == pytest.approx(exact["regret"])
    # `measured` is the recommendation itself, not the nearest grid cell.
    chunking = group["recommendation"]["primaries"]["chunking"]
    assert f"-{chunking['chunk_size']}" in measured["measured_config"]
    assert group["recommended_cell"]["in_grid"] is (exact["cells"] == 8)
    out = RecommendationOut.model_validate(analysis["pipeline_recommendation"])
    assert out.measured is not None and out.measured.rank == measured["rank"]

    signals = analysis["content_signals"]
    arguments: dict[str, Any] = {
        "metrics": analysis["profile_metrics"],
        "doc_type": analysis["document_type"],
        "corpus_size": "small",
    }
    same = engine.recommend(vocab, signals=signals, **arguments)
    assert same.measured is not None
    # Other content, or another choice of techniques, is not what was measured.
    other = {**signals, "total_words": signals["total_words"] + 1}
    assert engine.recommend(vocab, signals=other, **arguments).measured is None
    faster = engine.recommend(vocab, signals=signals, priority="speed", **arguments)
    if engine.primaries_of(faster.stages) != group["recommendation"]["primaries"]:
        assert faster.measured is None
    assert engine.recommend(vocab, doc_type="legal").measured is None  # requirements path

    path.write_text("{not json", encoding="utf-8")
    assert engine.recommend(vocab, signals=signals, **arguments).measured is None
    path.unlink()
    unchanged = engine.recommend(vocab, signals=signals, **arguments).as_dict()
    assert "measured" not in unchanged
    assert unchanged == {k: v for k, v in same.as_dict().items() if k != "measured"}
    assert RecommendationOut.model_validate(unchanged).measured is None


def test_calibrate_and_ab_commands_write_results_and_the_report(tmp_path: Path) -> None:
    grid = tmp_path / "grid.json"
    grid.write_text(json.dumps(small_grid().model_dump(mode="json")), encoding="utf-8")
    target = tmp_path / "report.md"
    common = ["--report", str(target), "--quiet"]
    runner = CliRunner()
    first = runner.invoke(
        app,
        ["calibrate", "--out", str(tmp_path / "calibration"), "--sweep", str(grid), *common],
    )
    assert first.exit_code == 0, first.output
    assert "run `retrivex bench ab`" in target.read_text(encoding="utf-8")
    second = runner.invoke(app, ["ab", "--out", str(tmp_path / "contextual_ab"), *common])
    assert second.exit_code == 0, second.output

    text = target.read_text(encoding="utf-8")
    calibration = json.loads((tmp_path / "calibration" / "results.json").read_text())
    summary = calibration["summary"]
    assert f"best config in {summary['top1']}/{summary['groups']} groups" in text
    assert "not independent validation" in text and "agent-curated" in text
    assert "run `retrivex" not in text
    assert str(ROOT) not in text + json.dumps(calibration)
    assert (tmp_path / "calibration" / "results.md").is_file()
    assert (tmp_path / "contextual_ab" / "results.md").is_file()


def test_missing_sweep_file_exits_1(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        app, ["calibrate", "--out", str(tmp_path), "--sweep", str(tmp_path / "no.json")]
    )
    assert result.exit_code == 1
    assert "not found" in result.output
