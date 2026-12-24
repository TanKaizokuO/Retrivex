"""Recommender calibration, contextual A/B, measured prior and the benchmark report (P22).

# covers: X-BEN-04, X-BEN-05, F-REC-06
"""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from retrivex.bench import calibrate, cli, report
from retrivex.bench.cli import app
from retrivex.bench.config import RerankerSpec, SweepSpec, load_sweep
from retrivex.bench.golden import load_corpus, load_golden
from retrivex.bench.sweep import prepare_items, run_sweep
from retrivex.providers.embeddings import catalogue
from retrivex.recommend import confidence, engine, evidence, vocabulary
from retrivex.recommend.modifiers import RULES_REVISION
from retrivex.rerank import registry as rerank_registry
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

    path = confidence.calibration_path(str(tmp_path / "default"), "retrivex-hash-384")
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
    assert unchanged["measured"] is None
    assert unchanged == {**same.as_dict(), "measured": None}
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


# -- the headline grid and other embedders (P22b) ------------------------------------------------


async def test_headline_leaves_stubbed_llm_cells_out_of_best_random_and_measured(
    tmp_path: Path,
) -> None:
    document = await calibration_document(
        small_grid(groups=["policy"]).model_copy(
            update={"rerankers": [RerankerSpec(name="bm25"), RerankerSpec(name="llm_pointwise")]}
        )
    )
    group = document["groups"][0]
    stubbed = [c for c in group["cells"] if c["label"].endswith("llm_pointwise")]
    real = [c for c in group["cells"] if c not in stubbed]
    for c in stubbed:  # a stub cell that would win must change nothing in the headline
        c["metrics"]["mrr@10"] = 1.0
    view = calibrate.headline_view(document)
    result = view["groups"]["policy"]["result"]
    scores = [c["metrics"]["mrr@10"] for c in real]
    assert view["excluded_rerankers"] == ["llm_pointwise"]
    assert view["cells"] == result["cells"] == len(real) == len(stubbed) == 4
    assert result["best_mrr"] == pytest.approx(max(scores))
    assert result["mean_regret_of_grid"] == pytest.approx(max(scores) - sum(scores) / 4)

    path = confidence.calibration_path(str(tmp_path / "default"), "retrivex-hash-384")
    path.parent.mkdir()
    path.write_text(json.dumps(document), encoding="utf-8")
    measured = confidence.measured_prior(
        path,
        signals=_signals("policy"),
        doc_type=group["doc_type"],
        config=group["recommendation"]["primaries"],
    )
    assert measured is not None
    assert (
        measured["cells"] == document["headline"]["groups"]["policy"]["recommended_result"]["cells"]
    )
    assert measured["cells"] < group["recommended_result"]["cells"]
    assert "retrivex-hash-384 embeddings" in measured["note"]
    other_embedder = {**group["recommendation"]["primaries"], "embedding": "retrivex-hash-768"}
    assert (
        confidence.measured_prior(
            path, signals=_signals("policy"), doc_type=group["doc_type"], config=other_embedder
        )
        is None
    )


def _signals(group: str) -> dict[str, float]:
    docs = [d for d in load_corpus(CORPUS) if d.group == group]
    analysis = calibrate.analysis_report.analyze_corpus(
        [calibrate.analysis_report.Source(d.name, d.text) for d in docs],
        vocabulary=vocabulary.build(calibrate.offline_settings()),
    )
    return analysis["content_signals"]


@pytest.mark.parametrize(
    ("method", "parameters", "stubbed"),
    [
        ("flashrank", {}, False),
        ("llm_pointwise", {}, True),
        ("cascade", {}, True),
        ("cascade", {"stages": [{"method": "bm25"}, {"method": "llm_listwise"}]}, True),
        ("cascade", {"stages": [{"method": "flashrank"}]}, False),
    ],
)
def test_which_rerankers_score_with_the_stub(
    method: str, parameters: dict[str, Any], stubbed: bool
) -> None:
    assert calibrate.uses_fake_llm(method, parameters) is stubbed


def test_benchmark_runs_never_recommend_a_cross_encoder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rerank_registry, "sentence_transformers_installed", lambda: True)
    settings = calibrate.offline_settings()
    assert vocabulary.build(settings).is_available("reranking", "cross_encoder")
    limited = calibrate.benchmark_vocabulary(settings)
    assert not limited.is_available("reranking", "cross_encoder")
    assert not limited.is_available("reranking", "bge")
    recommendation = engine.recommend(limited, signals={"total_words": 900})
    assert recommendation.stages["reranking"].primary.id == "flashrank"


@pytest.mark.parametrize(
    ("embedder", "revision", "name"),
    [
        ("retrivex-hash-384", 1, "calibration"),
        ("BAAI/bge-small-en-v1.5", 1, "calibration_bge"),
        ("retrivex-hash-384", 2, "calibration_v2"),
        ("BAAI/bge-small-en-v1.5", 2, "calibration_bge_v2"),
        ("retrivex-hash-768", 1, "calibration_retrivex-hash-768"),
        ("retrivex-hash-384", 3, "calibration_v3"),
        ("BAAI/bge-small-en-v1.5", 3, "calibration_bge_v3"),
    ],
)
def test_each_embedder_and_rules_revision_has_its_own_directory(
    embedder: str, revision: int, name: str
) -> None:
    assert confidence.calibration_dir_name(embedder, revision) == name


def test_embedder_option_runs_that_model_and_refuses_hosted_ones(tmp_path: Path) -> None:
    grid = tmp_path / "grid.json"
    grid.write_text(json.dumps(small_grid(groups=["policy"]).model_dump(mode="json")))
    runner = CliRunner()
    common = ["--sweep", str(grid), "--report", str(tmp_path / "report.md"), "--quiet"]
    hosted = runner.invoke(
        app, ["calibrate", "--embedder", "text-embedding-3-small", "--out", str(tmp_path), *common]
    )
    assert hosted.exit_code == 1 and "hash or local" in hosted.output

    out = tmp_path / "calibration_other"
    done = runner.invoke(
        app, ["calibrate", "--embedder", "retrivex-hash-768", "--out", str(out), *common]
    )
    assert done.exit_code == 0, done.output
    document = json.loads((out / "results.json").read_text(encoding="utf-8"))
    group = document["groups"][0]
    assert list(document["environment"]["embedding_providers"]) == ["retrivex-hash-768"]
    assert group["recommendation"]["primaries"]["embedding"] == "retrivex-hash-768"
    assert all("retrivex-hash-768" in c["label"] for c in group["cells"])


async def test_report_leads_with_the_real_embedder_and_shows_before_and_after() -> None:
    hashed = await calibration_document(small_grid(groups=["policy"]))
    real = json.loads(json.dumps(hashed))
    real["environment"]["embedding_providers"] = {"BAAI/bge-small-en-v1.5": "local"}
    old, new = {**real, "rules_revision": 1}, {**real, "rules_revision": 2}
    text = report.render_benchmark_report([hashed, old, new], [])
    result = text.split("## Result")[1].split("## Read this first")[0]
    assert "With `BAAI/bge-small-en-v1.5` embeddings and the corrected rules" in result
    assert "a random grid cell" in result and "the fixed default" in result
    assert result.index("bge-small") < result.index("retrivex-hash-384")
    assert "## The short-document modifier: before and after" in text
    assert "not an independent test" in text and "No cross-encoder" in text


@pytest.mark.parametrize(
    ("regret", "other", "words"),
    [(0.1, 0.2, "beats"), (0.2, 0.1, "does worse than"), (0.1, 0.105, "is no different from")],
)
def test_verdict_wording(regret: float, other: float, words: str) -> None:
    assert report._against(regret, other) == words


# -- the evidence-based rules (R4) -----------------------------------------------------------------

BGE = "BAAI/bge-small-en-v1.5"


def test_a_benchmark_run_with_bge_recommends_no_reranker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(catalogue, "sentence_transformers_installed", lambda: True)
    vocab = calibrate.benchmark_vocabulary(calibrate.offline_settings(BGE))
    recommendation = engine.recommend(vocab, signals={"total_words": 900})
    assert recommendation.stages["embedding"].primary.id == BGE
    assert recommendation.stages["reranking"].primary.params == {"method": "none"}
    assert confidence.calibration_dir_name(BGE, RULES_REVISION) == "calibration_bge_v3"


def test_every_quoted_figure_is_in_the_committed_evidence() -> None:
    document = json.loads(
        (ROOT / "bench" / "results" / "r4_evidence.json").read_text(encoding="utf-8")
    )
    data = document["embedders"][BGE]
    assert BGE.endswith(evidence.MEASURED_EMBEDDER)
    derived = data["derived"]
    rerank = derived["rerank_hybrid_none_to_bm25"]
    assert round(rerank["mean_left"], 3) == evidence.PLAIN_MRR
    assert round(rerank["mean_right"], 3) == evidence.BM25_MRR
    hybrid = derived["semantic_to_hybrid"]
    assert (
        hybrid["right_better"],
        hybrid["pairs"],
    ) == (evidence.HYBRID_BETTER_PAIRS, evidence.RETRIEVAL_PAIRS)

    seconds: list[float] = []
    cells: dict[str, dict[str, float]] = {}
    for group, measured in data["measured"]["groups"].items():
        for c in measured["cells"]:
            if c["chunker"] == "recursive-512/50":
                cells.setdefault(c["reranker"], {})[group] = c["mrr@10"]
                if c["reranker"] == "bge":
                    seconds.append(c["latency_ms"]["p50"] / 1000)
    assert round(cells["none"]["code"], 2) == evidence.CODE_PLAIN_MRR
    assert round(cells["bge"]["code"], 2) == evidence.CODE_CROSS_ENCODER_MRR
    assert (round(min(seconds)), round(max(seconds))) == evidence.CROSS_ENCODER_SECONDS
    # "made no clear difference elsewhere": under two questions' worth of MRR in every other group.
    others = [g for g in cells["bge"] if g != "code"]
    assert len(others) == 3
    assert all(abs(cells["bge"][g] - cells["none"][g]) < 0.04 for g in others)

    # The rules named as measured fired on the sample corpus and did not beat the default with the
    # neural model; the hash favoured exactly the two the text says it did.
    hashed = document["embedders"]["retrivex-hash-384"]["derived"]["chunker_minus_default"]
    fired = {
        "headings": ("heading_based-600/75", "technical"),
        "support_qa": ("paragraph-400/50", "support"),
        "modifier_complex_structure": ("heading_based-512/50", "policy"),
    }
    assert set(fired) == evidence.RULES_MEASURED
    for rule, (chunker, group) in fired.items():
        assert derived["chunker_minus_default"][chunker][group] <= 1e-9, rule
        assert (hashed[chunker][group] > 1e-9) == (rule in evidence.RULES_THE_HASH_FAVOURED)


def test_the_committed_report_is_what_the_committed_results_render(tmp_path: Path) -> None:
    target = cli._write_report(ROOT / "bench" / "results", tmp_path / "report.md")
    assert target is not None
    published = ROOT / "docs" / "benchmark-report.md"
    assert target.read_text(encoding="utf-8") == published.read_text(encoding="utf-8")


def _as_bge(document: dict[str, Any], revision: int) -> dict[str, Any]:
    copy: dict[str, Any] = json.loads(json.dumps(document))
    copy["environment"]["embedding_providers"] = {BGE: "local"}
    copy["rules_revision"] = revision
    return copy


async def test_the_report_of_rules_chosen_on_these_numbers_claims_no_win() -> None:
    hashed = await calibration_document(small_grid())
    after = _as_bge(hashed, 3)
    before = _as_bge(hashed, 2)
    for group in after["groups"]:  # three groups take the default, one does not
        primaries_ = group["recommendation"]["primaries"]
        primaries_["reranking"] = {"method": "none"}
        if group["group"] != "code":
            primaries_["chunking"] = {"method": "recursive", "chunk_size": 512, "overlap": 50}
    for document in (before, after):
        document["headline"] = calibrate.headline_view(document)
    after["headline"]["recommended_summary"]["mean_regret"] = 0.0  # however good it looks
    text = report.render_benchmark_report([before, after], [])
    result = text.split("## Result")[1].split("|", 1)[0]
    assert "evidence-based rules" in result and "3 of 4 groups" in result
    assert "chosen on these same numbers" in result
    assert "do not show that the recommender beats the default" in result
    assert "beats the fixed default" not in text
    section = text.split("## R4 rules: before and after")[1].split("\n## ")[0]
    assert "(not in: code)" in section and "not a test of them" in section
    assert "## What explained the recommender's result before R4" in text

    # On another corpus the rules were not chosen on the numbers.
    for document in (before, after):
        document["environment"]["in_sample"] = False
    other = report.render_benchmark_report([before, after], [])
    assert "chosen on these" not in other


async def test_one_best_per_group_counts_the_recommendation_for_every_choice() -> None:
    document = await calibration_document(small_grid(groups=["code"]))
    group = document["groups"][0]
    group["recommended_cell"] = {**group["recommended_cell"], "id": "off-grid"}
    group["recommended_cell"]["metrics"] = {
        **group["recommended_cell"]["metrics"],
        report.MRR_KEY: 1.0,
    }
    view = document["headline"] = calibrate.headline_view(document)
    one = report._one_best(document)
    assert one is not None
    default = view["groups"]["code"]["default_result"]
    assert one["recommender"] == 0
    assert one["default"] == pytest.approx(1.0 - default["mrr"])
    assert one["default"] > default["regret"]
    grid = [c["metrics"][report.MRR_KEY] for c in group["cells"]]
    assert one["random"] == pytest.approx(1.0 - sum(grid) / len(grid))


# -- review A9: sentences that hold for the sample corpus only -------------------------------------


def test_another_corpus_gets_no_authorship_or_sample_reranker_claim() -> None:
    path = ROOT / "bench" / "results" / "calibration_v2" / "results.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["headline"] = calibrate.headline_view(document)
    claims = ("written by coding agents for this project", "it recommends `flashrank` (BM25) here")
    sample = report.render_benchmark_report([document], [])
    assert all(claim in sample for claim in claims)

    document["environment"] |= {"in_sample": False, "corpus": "theirs", "golden": "q.jsonl"}
    other = report.render_benchmark_report([document], [])
    assert not [claim for claim in claims if claim in other]
    assert "agent-curated" not in other
    assert "how this corpus and its questions were written is not recorded" in other
    assert "**No cross-encoder** was run in these calibrations" in other
