"""The benchmark refuses what it cannot measure and says what it left out (M1a).

covers: X-BEN-03, X-BEN-04, X-BEN-05, F-EVL-10
"""

import asyncio
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from retrivex.bench import calibrate, cli, parity, report, sweep, synth
from retrivex.bench.config import SweepError, SweepSpec
from retrivex.bench.golden import (
    CorpusDoc,
    GoldenError,
    GoldenItem,
    check_groups,
    count_quote,
    load_corpus,
    load_golden,
    parse_jsonl,
    resolve_items,
)
from retrivex.providers.errors import ProviderError
from retrivex.recommend import confidence
from retrivex.rerank import registry as rerank_registry

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "samples" / "corpus"
GOLDEN = ROOT / "samples" / "golden" / "acme.jsonl"
QUOTE = "Invoices are kept for seven years and then destroyed."


def grid(**changes: Any) -> SweepSpec:
    data: dict[str, Any] = {
        "name": "guards",
        "chunkers": [
            {"method": "recursive", "chunk_size": 512, "overlap": 50},
            {"method": "recursive", "chunk_size": 1024, "overlap": 100},
        ],
        "retrievers": [{"name": "keyword"}, {"name": "hybrid", "params": {"alpha": 0.7}}],
        "rerankers": ["none", "bm25", "llm_pointwise"],
        "groups": ["code", "policy"],
    }
    data.update(changes)
    return SweepSpec.model_validate(data)


def doc(name: str, group: str, text: str) -> CorpusDoc:
    return CorpusDoc(name=name, group=group, title=name, text=text)


def item(item_id: str, group: str, name: str | None, quote: str | None = QUOTE) -> GoldenItem:
    return GoldenItem(
        id=item_id,
        group=group,
        question="How long are invoices kept?",
        doc=name,
        evidence=[quote] if quote else [],
    )


@pytest.fixture(scope="module")
def corpus() -> list[CorpusDoc]:
    return load_corpus(CORPUS)


@pytest.fixture(scope="module")
def golden() -> list[GoldenItem]:
    return load_golden(GOLDEN)


# -- golden sets that do not fit the corpus ------------------------------------------------------


def _unknown_doc(items: list[GoldenItem]) -> list[GoldenItem]:
    first = next(i for i in items if i.group == "policy" and i.answerable)
    return [first.model_copy(update={"id": "bad", "doc": "no_such.txt"}), *items]


def _wrong_group(items: list[GoldenItem]) -> list[GoldenItem]:
    first = next(i for i in items if i.group == "policy" and i.answerable)
    return [first.model_copy(update={"id": "bad", "group": "code"}), *items]


def _unknown_group(items: list[GoldenItem]) -> list[GoldenItem]:
    return [item("bad", "polcy", None, None), *items]


def _empty_group(items: list[GoldenItem]) -> list[GoldenItem]:
    return [i for i in items if not (i.group == "policy" and i.answerable)]


@pytest.mark.parametrize(
    ("spoil", "error", "named"),
    [
        (_unknown_doc, SweepError, "bad"),
        (_wrong_group, GoldenError, "bad"),
        (_unknown_group, GoldenError, "bad"),
        (_empty_group, GoldenError, "policy"),
    ],
)
async def test_a_golden_set_that_does_not_fit_stops_before_any_sweep(
    monkeypatch: pytest.MonkeyPatch,
    corpus: list[CorpusDoc],
    golden: list[GoldenItem],
    spoil: Callable[[list[GoldenItem]], list[GoldenItem]],
    error: type[Exception],
    named: str,
) -> None:
    calls: list[Any] = []

    async def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        raise AssertionError("a sweep started")

    monkeypatch.setattr(calibrate, "run_sweep", spy)
    with pytest.raises(error, match=named):
        await calibrate.run_calibration(grid(), corpus, spoil(golden), corpus="c", golden="g")
    assert calls == []


@pytest.mark.parametrize("command", ["run", "ab"])
def test_run_and_ab_check_the_groups(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, golden: list[GoldenItem], command: str
) -> None:
    async def spy(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a sweep started")

    monkeypatch.setattr(sweep, "run_sweep", spy)
    monkeypatch.setattr(calibrate, "run_ab", spy)
    bad = tmp_path / "bad.jsonl"
    bad.write_text(
        "".join(i.model_dump_json(exclude={"spans"}) + "\n" for i in _wrong_group(golden)),
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        cli.app, [command, "--golden", str(bad), "--out", str(tmp_path / "out")]
    )
    assert result.exit_code == 1, result.output
    assert "another group: bad" in result.output
    assert not (tmp_path / "out").exists()


def test_check_groups_lists_ten_ids_and_unknown_sweep_groups() -> None:
    docs = [doc("a.txt", "policy", QUOTE)]
    items = [item(f"q{n:02}", "nope", "a.txt") for n in range(12)]
    with pytest.raises(GoldenError) as failure:
        check_groups(docs, items, ["policy", "extra"])
    text = str(failure.value)
    assert "q09" in text and "q10" not in text and "and 2 more" in text
    assert "sweep groups not in the corpus: extra" in text
    assert "groups without an answerable item: policy" in text
    check_groups(docs, [], require_answerable=False)


def test_a_document_left_out_by_the_sweep_is_not_an_error() -> None:
    docs = [doc("a.txt", "policy", QUOTE), doc("b.txt", "policy", QUOTE)]
    items = [item("a", "policy", "a.txt"), item("b", "policy", "b.txt")]
    spec = grid(groups=["policy"], documents=["a.txt"])
    selected, resolved = sweep.prepare_items(spec, docs, items)
    assert [d.name for d in selected] == ["a.txt"]
    assert [i.id for i in resolved] == ["a"]
    with pytest.raises(SweepError, match="not in the corpus: c"):
        sweep.prepare_items(spec, docs, [*items, item("c", "code", "c.txt")])


def test_the_product_may_group_documents_by_file_type() -> None:
    docs = [doc("a.txt", "txt", QUOTE), doc("b.md", "md", "Nothing about invoices here.")]
    _, resolved = sweep.prepare_items(grid(groups=None), docs, [item("a", "policy", "a.txt")])
    assert [i.id for i in resolved] == ["a"]


# -- a quote that occurs twice --------------------------------------------------------------------


def test_occurrences_are_counted_over_line_breaks_and_overlaps() -> None:
    assert count_quote("ab  ab\nab", "ab ab") == 2
    assert count_quote("nothing", "absent") == count_quote("nothing", "  ") == 0
    twice = resolve_items([item("a", "policy", "a.txt")], {"a.txt": f"{QUOTE}\n\n{QUOTE}"})
    assert twice.ok and twice.ambiguous == [("a", 0)]
    assert resolve_items([item("a", "policy", "a.txt")], {"a.txt": QUOTE}).ambiguous == []


async def test_a_repeated_quote_is_refused_by_the_sweep_and_parity() -> None:
    docs = [doc("a.txt", "policy", f"{QUOTE} {QUOTE}")]
    items = [item("a", "policy", "a.txt")]
    with pytest.raises(SweepError, match=r"quote a longer passage: a#0"):
        sweep.prepare_items(grid(groups=None), docs, items)
    with pytest.raises(SweepError, match=r"quote a longer passage: a#0"):
        # Refused before the database or the embedder is touched.
        await parity.run_parity(
            cast(Any, None), docs, items, cast(Any, None), corpus="c", golden="g"
        )


def test_offline_synthesis_never_picks_a_repeated_quote() -> None:
    once = "The Billing Service stores 42 Invoice records for the Finance Team every single day."
    other = "Refund requests are answered by the support desk within five working days."
    picked = synth.generate_offline({"a.txt": f"{once}\n{other}\n"}, 5)
    assert once in [i.evidence[0] for i in picked]
    repeated = synth.generate_offline({"a.txt": f"{once}\n{other}\n{once}\n"}, 5)
    assert [i.evidence[0] for i in repeated] == [other]


# -- a query that fails ----------------------------------------------------------------------------


def _fail_one_rerank(monkeypatch: pytest.MonkeyPatch, question: str) -> None:
    build = rerank_registry.build

    def flaky_build(*args: Any, **kwargs: Any) -> Any:
        reranker = build(*args, **kwargs)
        rerank = reranker.rerank

        async def flaky(query: str, items: Any, top_k: int) -> Any:
            if query == question:
                raise ProviderError("secret detail from the provider", provider="stub")
            return await rerank(query, items, top_k)

        monkeypatch.setattr(reranker, "rerank", flaky)
        return reranker

    monkeypatch.setattr(rerank_registry, "build", flaky_build)


def test_one_failed_query_fails_the_cell_and_bench_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    golden: list[GoldenItem],
) -> None:
    questions = [i for i in golden if i.group == "policy"]
    _fail_one_rerank(monkeypatch, questions[0].question)
    scored: list[int] = []
    raw_top1 = sweep.raw_top1

    def spy(ranking: Any, kind: Any) -> Any:
        scored.append(len(ranking))
        return raw_top1(ranking, kind)

    monkeypatch.setattr(sweep, "raw_top1", spy)
    spec_path = tmp_path / "spec.json"
    spec = grid(
        chunkers=[{"method": "recursive"}],
        retrievers=[{"name": "keyword"}],
        rerankers=["bm25"],
        groups=["policy"],
    )
    spec_path.write_text(json.dumps(spec.model_dump(mode="json")), encoding="utf-8")
    out = tmp_path / "out"
    result = CliRunner().invoke(
        cli.app, ["run", "--sweep", str(spec_path), "--out", str(out), "--quiet"]
    )
    assert result.exit_code == 1, result.output
    assert (out / "results.json").is_file(), (result.output, result.exception)
    [cell] = json.loads((out / "results.json").read_text(encoding="utf-8"))["configs"]
    assert cell["status"] == "failed"
    assert cell["error"] == f"1 of {len(questions)} queries failed (ProviderError)"
    assert cell["quality"]["failed_queries"] == 1
    assert cell["quality"]["answerable_items"] == sum(i.answerable for i in questions)
    for field in ("metrics", "per_group", "latency_ms", "chunks", "cost", "unanswerable"):
        assert cell[field] == {}
    assert len(scored) == len(questions) - 1
    assert "secret detail" not in (out / "results.md").read_text(encoding="utf-8")


# -- means over one set of groups ------------------------------------------------------------------

Fails = Callable[[SweepSpec, Any], bool]


def _fail_cells(monkeypatch: pytest.MonkeyPatch, predicate: Fails) -> None:
    run_cell = sweep._run_cell

    async def flaky(spec: SweepSpec, config: Any, *args: Any) -> Any:
        if predicate(spec, config):
            return sweep._failed_cell(config, "3 of 80 queries failed (ProviderError)")
        return await run_cell(spec, config, *args)

    monkeypatch.setattr(sweep, "_run_cell", flaky)


def _exact_of_policy(spec: SweepSpec, config: Any) -> bool:
    return spec.size == 1 and spec.groups == ["policy"]


def _calibrate(tmp_path: Path, spec: SweepSpec) -> tuple[Any, dict[str, Any], str]:
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec.model_dump(mode="json")), encoding="utf-8")
    out = tmp_path / "calibration"
    result = CliRunner().invoke(
        cli.app, ["calibrate", "--sweep", str(spec_path), "--out", str(out), "--quiet"]
    )
    assert (out / "results.json").is_file(), (result.output, result.exception)
    document = json.loads((out / "results.json").read_text(encoding="utf-8"))
    return result, document, (tmp_path / "benchmark-report.md").read_text(encoding="utf-8")


def _assert_only_code_is_averaged(view: dict[str, Any]) -> None:
    code = view["groups"]["code"]
    assert [g["group"] for g in view["incomplete"]] == ["policy"]
    for summary, record in (
        ("summary", "result"),
        ("recommended_summary", "recommended_result"),
        ("default_summary", "default_result"),
    ):
        assert view[summary]["groups"] == 1
        assert view[summary]["mean_regret"] == pytest.approx(code[record]["regret"])
    assert view["summary"]["mean_regret_of_grid"] == pytest.approx(
        code["result"]["mean_regret_of_grid"]
    )


@pytest.mark.parametrize("failure", ["exact", "best"])
def test_a_failed_cell_takes_its_group_out_of_every_mean(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    corpus: list[CorpusDoc],
    golden: list[GoldenItem],
    failure: str,
) -> None:
    predicate = _exact_of_policy
    if failure == "best":
        healthy = asyncio.run(
            calibrate.run_calibration(grid(), corpus, golden, corpus="c", golden="g")
        )
        assert healthy["incomplete"] == [] == healthy["failed_cells"]
        assert healthy["headline"]["recommended_summary"]["groups"] == 2
        # The headline's best: the full grid's may be a stub cell, which the headline ignores.
        best = healthy["headline"]["groups"]["policy"]["result"]["best_labels"][0]

        def predicate(spec: SweepSpec, config: Any) -> bool:
            own_grid = spec.groups == ["policy"] and spec.documents is not None and spec.size > 1
            return own_grid and config.label == best

    _fail_cells(monkeypatch, predicate)
    result, document, text = _calibrate(tmp_path, grid())

    assert result.exit_code == 1, result.output
    assert "cell(s) failed: policy" in result.output
    [failed] = document["failed_cells"]
    assert (failed["group"], failed["scope"]) == (
        "policy",
        "exact" if failure == "exact" else "grid",
    )
    assert [g["group"] for g in document["incomplete"]] == ["policy"]
    for key in ("summary", "recommended_summary", "default_summary", "whole_corpus_summary"):
        assert document[key]["groups"] == 1
    _assert_only_code_is_averaged(document["headline"])
    _assert_only_code_is_averaged(document["headline"]["budget"])
    assert "1 of 2 groups; missing: policy (" in text
    assert "Failed cells:" in text and "queries failed (ProviderError)" in text


def test_a_stub_scored_recommendation_is_left_out_of_the_headline_without_failing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recommend = calibrate.group_recommendation

    def stubbed(docs: Any, settings: Any) -> dict[str, Any]:
        out = recommend(docs, settings)
        if docs[0].group == "policy":
            out["primaries"]["reranking"] = {"method": "llm_pointwise"}
        return out

    monkeypatch.setattr(calibrate, "group_recommendation", stubbed)
    result, document, text = _calibrate(tmp_path, grid())

    assert result.exit_code == 0, result.output
    assert document["failed_cells"] == []
    _assert_only_code_is_averaged(document["headline"])
    # In the full grid the stub's cells count like any other.
    assert document["incomplete"] == [] and document["summary"]["groups"] == 2
    assert "1 of 2 groups; missing: policy (exact recommendation scored by the stub LLM)" in text


@pytest.mark.parametrize("everything", [False, True])
def test_the_report_has_no_verdict_when_every_group_is_incomplete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, everything: bool
) -> None:
    _fail_cells(monkeypatch, lambda spec, config: everything or spec.size == 1)
    spec = grid(retrievers=[{"name": "semantic"}, {"name": "mmr"}])
    result, document, text = _calibrate(tmp_path, spec)

    assert result.exit_code == 1, result.output
    assert "no verdict" in result.output
    for view in (document, document["headline"], document["headline"]["budget"]):
        assert view["summary"] is None and view["recommended_summary"] is None
        assert len(view["incomplete"]) == 2
    assert "no verdict: no group could be measured completely" in text
    assert "0 of 2 groups; missing: code (" in text
    assert (tmp_path / "calibration" / "results.md").is_file()


def test_a_chunker_that_failed_in_one_group_keeps_the_mmr_columns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fail_cells(
        monkeypatch,
        lambda spec, config: spec.groups == ["code"] and config.chunker.chunk_size == 1024,
    )
    spec = grid(retrievers=[{"name": "semantic"}, {"name": "mmr"}], groups=["code", "policy"])
    _, _, text = _calibrate(tmp_path, spec)
    section = text.split("## Where MMR could not differ")[1].split("\n## ")[0]
    row = next(line for line in section.splitlines() if line.startswith("| recursive-1024"))
    assert row.split("|")[2].strip() == "n/a" and row.split("|")[3].strip() != "n/a"


# -- another corpus --------------------------------------------------------------------------------


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A throwaway copy of what the commands read and write, with another corpus in `other/`."""
    root = tmp_path / "repo"
    shutil.copytree(CORPUS, root / "samples" / "corpus")
    shutil.copytree(ROOT / "bench" / "sweeps", root / "bench" / "sweeps")
    shutil.copytree(
        ROOT / "bench" / "results",
        root / "bench" / "results",
        ignore=shutil.ignore_patterns(".cache", "heldout_*"),
    )
    (root / "samples" / "golden").mkdir()
    shutil.copy(GOLDEN, root / "samples" / "golden" / GOLDEN.name)
    (root / "docs").mkdir()
    shutil.copy(ROOT / "docs" / "benchmark-report.md", root / "docs")
    shutil.copytree(CORPUS, root / "other" / "corpus")
    with (root / "other" / "corpus" / "faq.txt").open("a", encoding="utf-8") as faq:
        faq.write("\nOne more line that the sample corpus does not have.\n")
    small = grid(chunkers=[{"method": "recursive"}], rerankers=["none"], groups=["policy"])
    (root / "small.json").write_text(json.dumps(small.model_dump(mode="json")), encoding="utf-8")
    monkeypatch.setattr(cli, "ROOT", root)
    monkeypatch.chdir(root)
    return root


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.mark.parametrize(
    "arguments",
    [
        ["run", "--corpus", "other/corpus"],
        ["calibrate", "--corpus", "other/corpus"],
        ["ab", "--corpus", "other/corpus"],
        ["parity", "--corpus", "other/corpus"],
        ["calibrate", "--sweep", "small.json"],
        ["run", "--golden", "other/golden.jsonl"],
    ],
)
def test_other_inputs_need_an_out_directory(repo: Path, arguments: list[str]) -> None:
    before = _snapshot(repo)
    result = CliRunner().invoke(cli.app, arguments)
    assert result.exit_code == 2, result.output
    assert "--out is required" in result.output
    assert _snapshot(repo) == before


def _small_calibration(corpus_dir: str, out: str) -> Any:
    return CliRunner().invoke(
        cli.app,
        ["calibrate", "--corpus", corpus_dir, "--sweep", "small.json", "--out", out, "--quiet"],
    )


def test_another_corpus_is_refused_beside_the_published_results(repo: Path) -> None:
    before = _snapshot(repo)
    result = _small_calibration("other/corpus", "bench/results/calibration_x")
    assert result.exit_code == 1, result.output
    assert "measured on another corpus" in result.output
    assert _snapshot(repo) == before


def test_another_measurement_revision_is_refused_too(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    monkeypatch.setattr(report, "MEASUREMENT_REVISION", report.MEASUREMENT_REVISION + 1)
    result = _small_calibration("samples/corpus", "bench/results/calibration_x")
    assert result.exit_code == 1 and "measurement revision" in result.output


def test_the_sample_corpus_may_join_results_written_without_hashes(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    # Such results are revision 1, so make the copies and the running code exactly that.
    monkeypatch.setattr(report, "MEASUREMENT_REVISION", 1)
    for published in (repo / "bench" / "results").glob("*/results.json"):
        document = json.loads(published.read_text(encoding="utf-8"))
        for key in ("corpus_sha256", "golden_sha256", "measurement_revision"):
            document["environment"].pop(key, None)
        published.write_text(json.dumps(document), encoding="utf-8")
    result = _small_calibration("samples/corpus", "bench/results/calibration_x")
    assert result.exit_code == 0, result.output
    path = repo / "bench" / "results" / "calibration_x" / "results.json"
    environment = json.loads(path.read_text(encoding="utf-8"))["environment"]
    assert environment["in_sample"] is True and environment["measurement_revision"] == 1
    assert len(environment["corpus_sha256"]) == len(environment["golden_sha256"]) == 64


def test_a_directory_the_report_does_not_cover_leaves_it_alone(repo: Path) -> None:
    published = (repo / "docs" / "benchmark-report.md").read_bytes()
    result = _small_calibration("other/corpus", "bench/results/heldout_x")
    assert result.exit_code == 0, result.output
    assert "no report written" in result.output
    path = repo / "bench" / "results" / "heldout_x" / "results.json"
    assert json.loads(path.read_text(encoding="utf-8"))["environment"]["in_sample"] is False
    assert (repo / "docs" / "benchmark-report.md").read_bytes() == published
    assert not (repo / "bench" / "results" / "benchmark-report.md").exists()


def test_a_report_with_no_results_is_not_written(tmp_path: Path) -> None:
    assert cli._write_report(tmp_path, tmp_path / "report.md") is None
    assert not (tmp_path / "report.md").exists()


def test_results_of_another_corpus_claim_no_in_sample_history(tmp_path: Path) -> None:
    path = ROOT / "bench" / "results" / "calibration_v2" / "results.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["headline"] = calibrate.headline_view(document)
    sample = report.render_benchmark_report([document], [])
    assert "In-sample" in sample and "What was wrong with" in sample
    assert "Corpus: corpus, questions: acme.jsonl" in sample

    document["environment"] |= {"in_sample": False, "corpus": "theirs", "golden": "q.jsonl"}
    other = report.render_benchmark_report([document], [])
    assert "In-sample" not in other and "in-sample cells" not in other
    assert "What was wrong with" not in other
    assert "Corpus: theirs, questions: q.jsonl. Not the sample corpus." in other
    assert "Corpus: theirs, questions: q.jsonl." in calibrate.render_calibration(document)

    group = document["groups"][0]
    arguments: dict[str, Any] = {
        "signals": {},
        "doc_type": group["doc_type"],
        "config": group["recommendation"]["primaries"],
    }
    # The fingerprint is replaced so that only `in_sample` decides.
    group["signals_fingerprint"] = confidence.signals_fingerprint({}, group["doc_type"])
    stored = tmp_path / "results.json"
    stored.write_text(json.dumps(document), encoding="utf-8")
    assert confidence.measured_prior(stored, **arguments) is None
    del document["environment"]["in_sample"]
    stored.write_text(json.dumps(document), encoding="utf-8")
    assert confidence.measured_prior(stored, **arguments) is not None


def test_labels_of_another_corpus_are_not_called_agent_curated(tmp_path: Path) -> None:
    golden = tmp_path / "q.jsonl"
    golden.write_text("{}\n", encoding="utf-8")
    other = cli._identity([], tmp_path, golden)
    assert other["label_source"] == "not recorded (another corpus)"
    sample = cli._identity([], ROOT / cli.DEFAULT_CORPUS, ROOT / cli.DEFAULT_GOLDEN)
    assert "label_source" not in sample  # the sample results keep what they say


def test_a_golden_line_full_of_unknown_keys_gives_a_short_message() -> None:
    line = json.dumps({f"{i}" + "k" * 1000: 1 for i in range(500)})
    with pytest.raises(GoldenError) as raised:
        parse_jsonl(line)
    assert str(raised.value).startswith("line 1: invalid item (")
    assert len(str(raised.value)) < 3_000 and "more)" in str(raised.value)
