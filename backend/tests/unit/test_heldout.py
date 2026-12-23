"""The held-out comparison and its tooling, on made-up documents and results only.

covers: X-BEN-04, F-REC-06
"""

import asyncio
import copy
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from retrivex.bench import calibrate, cli, heldout, report
from retrivex.bench.config import SweepError, SweepSpec
from retrivex.bench.golden import CorpusDoc, GoldenError, GoldenItem, load_corpus
from retrivex.bench.sweep import BUDGET_MRR
from retrivex.recommend import confidence
from retrivex.recommend.modifiers import RULES_REVISION

ROOT = Path(__file__).resolve().parents[3]
MODEL = "retrivex-hash-384"
MRR = report.MRR_KEY
SPEC = SweepSpec.model_validate(
    {
        "name": "heldout",
        "chunkers": [
            {"method": "recursive", "chunk_size": 512, "overlap": 50},
            {"method": "recursive", "chunk_size": 1024, "overlap": 100},
        ],
        "embedding_models": [MODEL],
        "retrievers": [{"name": "keyword"}, {"name": "hybrid", "params": {"alpha": 0.7}}],
        "rerankers": ["none", "bm25", "llm_pointwise"],
    }
)


def primaries(size: int = 512, overlap: int = 50, reranking: str = "none") -> dict[str, Any]:
    return confidence.primary_config(
        {"method": "recursive", "chunk_size": size, "overlap": overlap},
        {"strategy": "hybrid"},
        {"method": reranking},
        MODEL,
    )


def cell_id(config: dict[str, Any]) -> str:
    return next(iter(calibrate.recommended_spec(config, SPEC).configs())).config_id


DEFAULT_ID = cell_id(primaries())


# -- made-up calibration documents ----------------------------------------------------------------


def cell(identifier: str, mrr: float, status: str = "ok") -> dict[str, Any]:
    ok = status == "ok"
    return {
        "id": identifier,
        "label": identifier,
        "status": status,
        "error": None if ok else "1 of 2 queries failed (RerankerError)",
        "metrics": {MRR: mrr, BUDGET_MRR: mrr} if ok else {},
    }


def grid_mrr(config: Any) -> float:
    if config.reranker.name == "llm_pointwise":
        return 1.0  # stubbed: must never be the best
    return 0.5 if config.config_id == DEFAULT_ID else 0.25


def document(revision: int, exact: dict[str, tuple[dict[str, Any], float]]) -> dict[str, Any]:
    """A calibration document whose groups recommend `exact[group] = (primaries, MRR)`."""
    groups = []
    for name, (config, mrr) in exact.items():
        groups.append(
            {
                "group": name,
                "documents": [f"{name}.txt"],
                "golden_counts": {"answerable": 2},
                "recommendation": {"primaries": config},
                "recommended_cell": cell(cell_id(config), mrr),
                "whole_corpus_result": {"mrr": 0.25},
                "cells": [cell(c.config_id, grid_mrr(c)) for c in SPEC.configs()],
            }
        )
    return {
        "rules_revision": revision,
        "environment": {
            "corpus_sha256": "c" * 64,
            "golden_sha256": "g" * 64,
            "measurement_revision": report.MEASUREMENT_REVISION,
            "git_sha": "abc1234",
        },
        "spec": SPEC.model_dump(mode="json"),
        "groups": groups,
    }


def pair(
    groups: int = 6, r4: float = 0.75, r3: float = 0.25
) -> tuple[dict[str, Any], dict[str, Any]]:
    names = [f"g{i}" for i in range(groups)]
    return (
        document(RULES_REVISION, {n: (primaries(600, 60), r4) for n in names}),
        document(2, {n: (primaries(800, 80), r3) for n in names}),
    )


def scores_of(r4: dict[str, Any], r3: dict[str, Any]) -> dict[str, Any]:
    """Two questions per group whose mean is each arm's cell MRR."""
    out: dict[str, Any] = {}
    for new, old in zip(r4["groups"], r3["groups"], strict=True):
        arms = {"r4": new["recommended_cell"], "r3": old["recommended_cell"]}
        arms["default"] = next(c for c in new["cells"] if c["id"] == DEFAULT_ID)
        out[new["group"]] = {
            arm: {"q1": c["metrics"].get(MRR, 0.0), "q2": c["metrics"].get(MRR, 0.0)}
            for arm, c in arms.items()
        }
    return out


def compared(groups: int = 6, r4: float = 0.75, r3: float = 0.25) -> dict[str, Any]:
    new, old = pair(groups, r4, r3)
    return heldout.compare(new, old, scores_of(new, old))


# -- statistics -----------------------------------------------------------------------------------


def test_bootstrap_is_reproducible_and_equal_differences_have_no_width() -> None:
    diffs = [0.1, -0.05, 0.2, 0.0, 0.15, 0.3]
    assert heldout.bootstrap_groups(diffs) == heldout.bootstrap_groups(diffs)
    assert heldout.bootstrap_groups(diffs) != heldout.bootstrap_groups(diffs, seed=7)
    low, high = heldout.bootstrap_groups(diffs)
    assert min(diffs) <= low < sum(diffs) / len(diffs) < high <= max(diffs)
    assert heldout.bootstrap_groups([0.25] * 6) == (0.25, 0.25)
    questions = [[0.5, -0.5, 0.0], [1.0, 0.0]]
    assert heldout.bootstrap_questions(questions) == heldout.bootstrap_questions(questions)
    assert heldout.bootstrap_questions([[0.25] * 3] * 2) == (0.25, 0.25)


@pytest.mark.parametrize(
    ("diffs", "ci", "expected"),
    [
        ([0.01] * 6, (0.01, 0.01), "not_distinguished"),
        ([0.011] * 6, (0.011, 0.011), "better"),
        ([0.009] * 6, (0.009, 0.009), "not_distinguished"),
        ([-0.01] * 6, (-0.01, -0.01), "not_distinguished"),
        ([-0.011] * 6, (-0.011, -0.011), "worse"),
        ([0.5] * 6, (0.0, 0.9), "not_distinguished"),
        ([-0.5] * 6, (-0.9, 0.0), "not_distinguished"),
        ([0.0] * 6, (0.0, 0.0), "same"),
        ([0.2] * 5, (0.2, 0.2), "higher"),
        ([-0.2] * 5, (-0.2, -0.2), "lower"),
        ([], None, "not_measured"),
    ],
)
def test_verdict(diffs: list[float], ci: tuple[float, float] | None, expected: str) -> None:
    assert heldout.verdict(diffs, ci) == expected


# -- the report -----------------------------------------------------------------------------------

PLANNED = {
    ("random", "better"): "On documents it was not tuned on, the recommender beats a randomly "
    "chosen configuration (+0.050 MRR@10, 95% interval +0.020 to +0.080).",
    ("random", "not_distinguished"): "The recommender is not shown to beat a randomly chosen "
    "configuration (+0.050, +0.020 to +0.080).",
    ("random", "worse"): "The recommender does worse than a randomly chosen configuration "
    "(+0.050, +0.020 to +0.080). It should not be relied on to choose a configuration.",
    ("default", "better"): "It also beats always using the default (+0.050, +0.020 to +0.080).",
    ("default", "same"): "It gives the same results as always using the default: its advice adds "
    "nothing measurable here.",
    ("default", "not_distinguished"): "It is not shown to beat always using the default (+0.050, "
    "+0.020 to +0.080); using the default is as good a choice on this evidence.",
    ("default", "worse"): "Always using the default would have been better (+0.050, +0.020 to "
    "+0.080). The exceptions the rules make to it cost quality here.",
    ("r3", "better"): "The R4 change helped: +0.050 over the previous rules (+0.020 to +0.080), as "
    "the in-sample analysis predicted.",
    ("r3", "not_distinguished"): "The R4 change is not shown to help on new data (+0.050, +0.020 "
    "to +0.080), although it did in-sample.",
    ("r3", "worse"): "The R4 change made results worse on new data (+0.050, +0.020 to +0.080). The "
    "in-sample gain did not carry over.",
}


@pytest.mark.parametrize(
    ("other", "verdict"),
    [(other, verdict) for other, table in heldout.SENTENCES.items() for verdict in table],
)
def test_every_verdict_renders_its_sentence_between_the_fixed_texts(
    other: str, verdict: str
) -> None:
    comparison = compared()
    difference = comparison["differences"][other]
    difference.update(verdict=verdict, mean=0.05, interval_groups=[0.02, 0.08])
    text = heldout.render(comparison)
    said = heldout.sentence(other, difference)
    assert said in text
    if (other, verdict) in PLANNED:
        assert said == PLANNED[other, verdict]
    first = (
        "The rules were fixed at commit cda1835 before this set was opened. In 0 of 6 groups they "
        "recommend the fixed default itself"
    )
    assert text.index(first) < text.index(said) < text.index("## Arms")
    assert heldout.LIMITATIONS.format(n=6) in text
    assert text.rstrip().endswith(heldout.LAST)
    order = ["## Arms", "## Differences", "## By group", "## Exclusions", "## Limitations"]
    assert [text.index(h) for h in order] == sorted(text.index(h) for h in order)


def test_fewer_than_six_groups_never_says_better() -> None:
    comparison = compared(groups=5)
    verdicts = {k: v["verdict"] for k, v in comparison["differences"].items()}
    assert verdicts == {"random": "higher", "default": "higher", "r3": "higher"}
    text = heldout.render(comparison)
    results = text[: text.index("## Arms")]
    assert "higher in these 5 groups" in results
    assert "beats" not in results and "better" not in results and "helped" not in results
    assert "too few groups for a reliable interval" in text
    assert {v["verdict"] for v in compared(groups=6)["differences"].values()} == {"better"}


def test_all_differences_zero_is_the_same() -> None:
    comparison = compared(r4=0.5, r3=0.5)
    assert comparison["differences"]["default"]["verdict"] == "same"
    assert comparison["differences"]["r3"]["verdict"] == "same"
    assert "It gives the same results as always using the default" in heldout.render(comparison)


def test_a_group_that_recommends_the_default_is_counted() -> None:
    new = document(RULES_REVISION, {"a": (primaries(), 0.5), "b": (primaries(600, 60), 0.75)})
    old = document(2, {"a": (primaries(800, 80), 0.25), "b": (primaries(800, 80), 0.25)})
    comparison = heldout.compare(new, old, scores_of(new, old))
    assert comparison["groups_recommending_default"] == 1
    assert "In 1 of 2 groups they recommend the fixed default" in heldout.render(comparison)


# -- what is compared -----------------------------------------------------------------------------


def test_regret_uses_one_shared_best_and_random_is_the_mean_of_the_headline_grid() -> None:
    comparison = compared(r4=0.625, r3=0.75)  # r3's cell is the best; the stubbed 1.0 never is
    group = comparison["groups"][0]
    assert comparison["headline_cells"] == 8
    assert group["best"]["mrr"] == 0.75
    arms = group["arms"]
    assert {a: arms[a]["regret"] for a in heldout.ARMS} == {
        "r4": 0.125,
        "r3": 0.0,
        "default": 0.25,
        "random": 0.75 - (0.5 + 7 * 0.25) / 8,
    }
    assert (arms["r3"]["top1"], arms["r4"]["top1"], arms["r4"]["top3"]) == (1.0, 0.0, 1.0)
    assert arms["random"]["top1"] == 0.0 and arms["random"]["top3"] == 1 / 8
    assert comparison["arms"]["random"]["mean_mrr"] == (0.5 + 7 * 0.25) / 8


def test_a_stub_scored_r3_group_leaves_only_the_r3_figures() -> None:
    new, old = pair()
    stubbed = primaries(800, 80, "llm_pointwise")
    old["groups"][0]["recommendation"]["primaries"] = stubbed
    old["groups"][0]["recommended_cell"] = cell(cell_id(stubbed), 1.0)
    scores = scores_of(new, old)
    del scores["g0"]["r3"]
    comparison = heldout.compare(new, old, scores)
    assert comparison["differences"]["r3"]["n"] == 5
    assert "g0" not in comparison["differences"]["r3"]["groups"]
    assert comparison["differences"]["default"]["n"] == 6
    assert comparison["differences"]["random"]["n"] == 6
    assert comparison["arms"]["r3"]["groups"] == 5 and comparison["arms"]["r4"]["groups"] == 6
    assert comparison["groups"][0]["best"]["mrr"] == 0.75  # not the stubbed cell
    text = heldout.render(comparison)
    assert "R3's means cover 5 groups, the other arms 6." in text
    assert "**g0**: R3 not measured, its recommendation is scored by the stub LLM" in text


def test_a_stub_scored_r4_recommendation_stops_the_comparison() -> None:
    new, old = pair()
    new["groups"][2]["recommendation"]["primaries"] = primaries(600, 60, "llm_pointwise")
    with pytest.raises(SweepError, match="r4 recommendation is scored by the stub"):
        heldout.compare(new, old, scores_of(new, old))


def _fail(document_: dict[str, Any], identifier: str | None) -> None:
    group = document_["groups"][0]
    if identifier is None:
        group["recommended_cell"] = cell(group["recommended_cell"]["id"], 0.0, "failed")
    else:
        group["cells"] = [
            cell(identifier, 0.0, "failed") if c["id"] == identifier else c for c in group["cells"]
        ]


@pytest.mark.parametrize("which", ["r4", "r3", "default", "grid"])
def test_a_failed_cell_leaves_the_group_out_of_every_difference(which: str) -> None:
    new, old = pair()
    other = next(i for i in heldout_ids() if i != DEFAULT_ID)
    if which in ("r4", "r3"):
        _fail(new if which == "r4" else old, None)
    else:
        for doc_ in (new, old):
            _fail(doc_, DEFAULT_ID if which == "default" else other)
    scores = scores_of(new, old)
    del scores["g0"]
    comparison = heldout.compare(new, old, scores)
    assert comparison["groups"][0]["status"] == "not_measured"
    assert {d["n"] for d in comparison["differences"].values()} == {5}
    assert {s["groups"] for s in comparison["arms"].values()} == {5}
    assert "**g0**: not measured" in heldout.render(comparison)


def heldout_ids() -> list[str]:
    return [c.config_id for c in heldout.headline_spec(SPEC).configs()]


def test_a_failed_stubbed_cell_changes_nothing() -> None:
    new, old = pair()
    stubbed = next(c.config_id for c in SPEC.configs() if c.reranker.name == "llm_pointwise")
    for doc_ in (new, old):
        _fail(doc_, stubbed)
    assert heldout.compare(new, old, scores_of(new, old))["differences"]["r3"]["n"] == 6


def _other_grid(new: dict[str, Any], old: dict[str, Any]) -> None:
    old["spec"] = {**old["spec"], "seed": 7}


def _other_cells(new: dict[str, Any], old: dict[str, Any]) -> None:
    old["groups"][1]["cells"] = old["groups"][1]["cells"][:-1]


def _other_metrics(new: dict[str, Any], old: dict[str, Any]) -> None:
    old["groups"][1]["cells"][0]["metrics"][MRR] += 1e-6


def _other_groups(new: dict[str, Any], old: dict[str, Any]) -> None:
    old["groups"] = old["groups"][:-1]


def _other_corpus(new: dict[str, Any], old: dict[str, Any]) -> None:
    old["environment"]["corpus_sha256"] = "d" * 64


def _swapped_rules(new: dict[str, Any], old: dict[str, Any]) -> None:
    new["rules_revision"], old["rules_revision"] = 2, RULES_REVISION


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_other_grid, "different grids"),
        (_other_cells, "different grid cells"),
        (_other_metrics, "different metrics"),
        (_other_groups, "different groups"),
        (_other_corpus, "corpus_sha256"),
        (_swapped_rules, "rules revision"),
    ],
)
def test_compare_refuses_results_that_do_not_match(
    change: Callable[[dict[str, Any], dict[str, Any]], None], message: str
) -> None:
    new, old = pair()
    scores = scores_of(new, old)
    change(new, old)
    with pytest.raises(SweepError, match=message):
        heldout.compare(new, old, scores)


def test_compare_refuses_question_scores_that_do_not_add_up() -> None:
    new, old = pair()
    scores = scores_of(new, old)
    off = copy.deepcopy(scores)
    off["g3"]["default"]["q1"] += 1e-6
    with pytest.raises(SweepError, match="question mean is not its cell's MRR"):
        heldout.compare(new, old, off)
    missing = copy.deepcopy(scores)
    del missing["g3"]["r4"]["q2"]
    with pytest.raises(SweepError, match="a score for each answerable question"):
        heldout.compare(new, old, missing)


# -- questions that cannot be used ----------------------------------------------------------------

QUOTE = "The harbour office keeps the tide tables for nine years."
TWICE = "Every visitor signs the book at the front desk."


def test_unusable_questions_are_left_out_with_a_reason() -> None:
    docs = [
        CorpusDoc("a.txt", "alpha", "a", f"{QUOTE}\n\n{TWICE}\n\n{TWICE}"),
        CorpusDoc("b.txt", "beta", "b", "Lamps on the north pier are checked every single week."),
    ]

    def record(identifier: str, **changes: Any) -> dict[str, Any]:
        base = {"id": identifier, "group": "alpha", "question": "q?", "doc": "a.txt"}
        return {**base, "evidence": [QUOTE], **changes}

    records = [
        record("good", difficulty="easy"),
        record("unanswerable", doc=None, evidence=[]),
        record("repeated", evidence=[TWICE]),
        record("mistagged", group="beta"),
        record("lost", evidence=["This sentence is nowhere in the document at all."]),
        record("short", evidence=["too short"]),
        record("elsewhere", doc="c.txt"),
        record("nogroup", group="gamma", doc=None, evidence=[]),
    ]
    items, excluded, dropped = heldout.split_items(records, docs)
    assert [i.id for i in items] == ["good", "unanswerable"]
    assert dropped == ["difficulty"]
    assert {e["id"]: e["reason"] for e in excluded} == {
        "repeated": "evidence quote found more than once in its document",
        "mistagged": "tagged with another group than its document's",
        "lost": "evidence quote not found in its document",
        "short": "evidence quote under 25 characters",
        "elsewhere": "names a document that is not in the corpus",
        "nogroup": "tagged with a group that is not in the corpus",
    }
    assert TWICE not in json.dumps(excluded)
    with pytest.raises(GoldenError, match="duplicate id"):
        heldout.split_items([record("x"), record("x")], docs)


# -- the harness ----------------------------------------------------------------------------------

PLACES = ["harbour", "orchard", "foundry", "library", "bakery", "quarry", "station", "vineyard"]


def _fact(group: str, place: str, number: int) -> str:
    return f"The {group} {place} keeps exactly {number} numbered {place} ledgers on its shelves."


def _write_corpus(root: Path) -> list[dict[str, Any]]:
    """Three made-up groups of one document each; returns the golden records."""
    (root / "corpus").mkdir()
    records: list[dict[str, Any]] = []
    manifest = []
    for offset, group in enumerate(("amber", "basalt", "cobalt")):
        paragraphs = []
        for number, place in enumerate(PLACES, start=10 * (offset + 1)):
            fact = _fact(group, place, number)
            filler = f"Staff of the {place} meet on day {number} to talk about {group} work. " * 4
            paragraphs.append(f"{fact} {filler}")
            records.append(
                {
                    "id": f"{group}-{place}",
                    "group": group,
                    "question": f"How many {place} ledgers does the {group} {place} keep?",
                    "doc": f"{group}.txt",
                    "evidence": [fact],
                }
            )
        (root / "corpus" / f"{group}.txt").write_text("\n\n".join(paragraphs), encoding="utf-8")
        manifest.append({"file": f"{group}.txt", "group": group})
    (root / "corpus" / "manifest.json").write_text(
        json.dumps({"documents": manifest}), encoding="utf-8"
    )
    return records


def _script(name: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "backend" / "src")}
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / name), *arguments],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=300,
    )


def _bench(*arguments: str) -> Any:
    return CliRunner().invoke(cli.app, list(arguments))


def test_supplied_recommendations_are_measured_and_the_rules_are_not_asked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    records = _write_corpus(tmp_path)
    docs = load_corpus(tmp_path / "corpus")
    items = [GoldenItem.model_validate(r) for r in records]

    def asked(*_: Any) -> dict[str, Any]:
        raise AssertionError("the rules were asked")

    monkeypatch.setattr(calibrate, "group_recommendation", asked)
    config = primaries(600, 60)
    supplied = {
        g: {
            "doc_type": "plain",
            "corpus_size": {},
            "signals_fingerprint": "f",
            "primaries": config,
            "augmentations": {},
            "confidence": 0.5,
        }
        for g in ("amber", "basalt", "cobalt")
    }
    run = calibrate.run_calibration(
        SPEC,
        docs,
        items,
        corpus="corpus",
        golden="golden",
        recommendations=supplied,
        rules_revision=2,
    )
    result = asyncio.run(run)
    assert result["rules_revision"] == 2
    assert [g["recommendation"]["primaries"] for g in result["groups"]] == [config] * 3
    assert {g["recommended_cell"]["id"] for g in result["groups"]} == {cell_id(config)}
    for bad, message in (
        ({"recommendations": supplied}, "rules revision"),
        ({"rules_revision": 2}, "rules revision"),
        ({"recommendations": {"amber": supplied["amber"]}, "rules_revision": 2}, "other groups"),
    ):
        with pytest.raises(SweepError, match=message):
            asyncio.run(calibrate.run_calibration(SPEC, docs, items, corpus="c", golden="g", **bad))


def test_the_whole_run_on_made_up_documents(tmp_path: Path) -> None:
    records = _write_corpus(tmp_path)
    # One repeated quote and one mistagged question, left out before anything is scored.
    records.append(
        {
            **records[0],
            "id": "twice",
            "evidence": ["Staff of the harbour meet on day 10 to talk about amber work."],
        }
    )
    records.append({**records[1], "id": "mistagged", "group": "cobalt"})
    raw = tmp_path / "raw.jsonl"
    raw.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    corpus, adapted = str(tmp_path / "corpus"), tmp_path / "adapted"
    arguments = ["--corpus", corpus, "--golden", str(raw), "--out", str(adapted)]

    refused = _script("adapt_holdout.py", *arguments, "--max-excluded", "1")
    assert refused.returncode == 1 and "stop and report" in refused.stderr
    assert not adapted.exists()
    done = _script("adapt_holdout.py", *arguments)
    assert done.returncode == 0, done.stderr
    assert "kept: 24, excluded: 2" in done.stdout
    assert "ledgers" not in done.stdout  # ids and reasons, never text

    golden = str(adapted / "golden.jsonl")
    old_rules = tmp_path / "r3.json"
    exported = _script(
        "export_recommendations.py",
        "--corpus", corpus, "--embedder", MODEL, "--out", str(old_rules),
    )  # fmt: skip
    assert exported.returncode == 0, exported.stderr
    assert f"RULES_REVISION: {RULES_REVISION}" in exported.stdout
    data = json.loads(old_rules.read_text(encoding="utf-8"))
    # Stand in for older rules: another configuration, one of them scored by the stub.
    data["rules_revision"] = 2
    data["groups"]["amber"]["primaries"] = primaries(1024, 100, "llm_pointwise")
    data["groups"]["basalt"]["primaries"] = primaries(800, 80)
    old_rules.write_text(json.dumps(data), encoding="utf-8")

    sweep = tmp_path / "sweep.json"
    sweep.write_text(json.dumps(SPEC.model_dump(mode="json")), encoding="utf-8")
    common = [
        "calibrate", "--quiet", "--sweep", str(sweep), "--corpus", corpus, "--golden", golden,
        "--report", str(tmp_path / "unused.md"),
    ]  # fmt: skip
    r4, r3 = tmp_path / "heldout_x", tmp_path / "heldout_x_rules_v2"
    first = _bench(*common, "--out", str(r4))
    assert first.exit_code == 0, first.output
    assert _bench(*common, "--recommendations", str(old_rules)).exit_code == 2  # needs --out
    other = _bench(*common, "--recommendations", str(old_rules), "--out", str(r3),
                   "--embedder", "BAAI/bge-small-en-v1.5")  # fmt: skip
    assert other.exit_code == 1 and not r3.exists()
    second = _bench(*common, "--recommendations", str(old_rules), "--out", str(r3))
    assert second.exit_code == 0, second.output
    assert cli._load_results(tmp_path) == []  # heldout_* never joins the benchmark report
    assert not (tmp_path / "unused.md").exists()

    report_path, out = tmp_path / "heldout-report.md", tmp_path / "out"
    arguments = [
        "heldout-report", "--r4", str(r4), "--r3", str(r3), "--corpus", corpus,
        "--golden", golden, "--exclusions", str(adapted / "exclusions.json"),
        "--set-fingerprint", "made-up", "--out", str(out), "--report", str(report_path),
    ]  # fmt: skip
    wrote = _bench(*arguments)
    assert wrote.exit_code == 0, wrote.output
    comparison = json.loads((out / heldout.COMPARISON_JSON).read_text(encoding="utf-8"))
    assert comparison["group_count"] == 3
    assert [g["questions"] for g in comparison["groups"]] == [8, 8, 8]  # the same for every arm
    assert comparison["rules_revision"] == {"r4": RULES_REVISION, "r3": 2}
    assert comparison["differences"]["r3"]["groups"] == ["basalt", "cobalt"]
    assert comparison["differences"]["default"]["n"] == 3
    assert {e["id"] for e in comparison["exclusions"]} == {"twice", "mistagged"}
    text = report_path.read_text(encoding="utf-8")
    assert "- `mistagged`: tagged with another group than its document's" in text
    assert "ledgers" not in text + json.dumps(comparison)
    again = _bench(*arguments)
    assert again.exit_code == 0 and report_path.read_text(encoding="utf-8") == text

    # A cell that fails in a real run: calibrate still writes (and exits 1), the group drops out.
    data["groups"]["cobalt"]["primaries"] = primaries(800, 80, "no_such_reranker")
    old_rules.write_text(json.dumps(data), encoding="utf-8")
    broken = tmp_path / "heldout_x_broken"
    third = _bench(*common, "--recommendations", str(old_rules), "--out", str(broken))
    assert third.exit_code == 1 and (broken / report.RESULTS_JSON).is_file()
    with_failure = arguments.copy()
    with_failure[with_failure.index("--r3") + 1] = str(broken)
    assert _bench(*with_failure).exit_code == 0
    partial = json.loads((out / heldout.COMPARISON_JSON).read_text(encoding="utf-8"))
    assert [g["status"] for g in partial["groups"]] == ["measured", "measured", "not_measured"]
    assert partial["differences"]["default"]["groups"] == ["amber", "basalt"]
    assert "**cobalt**: not measured" in report_path.read_text(encoding="utf-8")

    wrong = arguments.copy()
    wrong[wrong.index("--golden") + 1] = str(raw)
    refused_report = _bench(*wrong)
    assert refused_report.exit_code == 1 and "another corpus or golden" in refused_report.output


def test_the_benchmark_report_links_the_held_out_report_once_it_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    results = tmp_path / "bench" / "results" / "calibration_v3"
    results.mkdir(parents=True)
    published = ROOT / "bench" / "results" / "calibration_v3" / report.RESULTS_JSON
    (results / report.RESULTS_JSON).write_bytes(published.read_bytes())
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    target = tmp_path / "report.md"

    def rendered() -> str:
        assert cli._write_report(results.parent, target) == target
        return target.read_text(encoding="utf-8")

    assert "heldout-report.md" not in rendered()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "heldout-report.md").write_text("x", encoding="utf-8")
    text = rendered()
    link = text.index("[heldout-report.md](heldout-report.md)")
    assert text.index("## Read this first") < link < text.index("## Recommender calibration")
