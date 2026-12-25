"""The report built from the committed result documents (`bench.committed`).

The committed files are only read, and figures are compared with what they hold.

covers: X-BEN-03, X-BEN-04, X-BEN-05
"""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from retrivex.bench import committed

RESULTS = Path(__file__).resolve().parents[3] / "bench" / "results"


def _document(source: str) -> dict[str, Any]:
    return json.loads((RESULTS / source / "results.json").read_text(encoding="utf-8"))


def _write(root: Path, source: str, document: dict[str, Any] | str) -> None:
    (root / source).mkdir(parents=True, exist_ok=True)
    text = document if isinstance(document, str) else json.dumps(document)
    (root / source / "results.json").write_text(text, encoding="utf-8")


@pytest.fixture(scope="module")
def built() -> dict[str, Any]:
    return committed.build_report(committed.load_committed(RESULTS))


def test_every_committed_document_fits(built: dict[str, Any]) -> None:
    assert built["unreadable"] == []
    assert [s["source"] for s in built["sweeps"]] == ["default"]
    assert {c["source"] for c in built["calibrations"]} == {
        p.parent.name for p in RESULTS.glob("calibration*/results.json")
    }
    assert {c["source"] for c in built["holdout"]} == {"heldout_bge", "heldout_bge_rules_v2"}
    assert all(c["in_sample"] for c in built["calibrations"])
    assert not any(c["in_sample"] for c in built["holdout"])
    # Real embedders before the hash one; the newest rules first within an embedder.
    providers = [c["embedding_provider"] for c in built["calibrations"]]
    assert providers == sorted(providers, key=lambda p: p == "retrivex")
    assert built["calibrations"][0]["rules_revision"] > built["calibrations"][1]["rules_revision"]


def test_choices_equal_the_committed_headline(built: dict[str, Any]) -> None:
    for entry in [*built["calibrations"], *built["holdout"]]:
        headline = _document(entry["source"])["headline"]
        choices = {c["key"]: c for c in entry["choices"]}
        assert list(choices) == ["recommended", "nearest", "random", "default"]
        for key, name in (
            ("recommended", "recommended_summary"),
            ("nearest", "summary"),
            ("default", "default_summary"),
        ):
            for field in ("groups", "top1", "top3", "mean_regret", "max_regret"):
                assert choices[key][field] == headline[name][field]
        random = choices["random"]
        assert random["mean_regret"] == headline["summary"]["mean_regret_of_grid"]
        assert random["top1"] == headline["summary"]["expected_top1_by_chance"]
        assert random["max_regret"] is None


def test_groups_drop_the_cells_and_keep_the_results(built: dict[str, Any]) -> None:
    assert '"cells": [' not in json.dumps(built)
    entry = built["calibrations"][0]
    headline = _document(entry["source"])["headline"]["groups"]
    for row in entry["groups"]:
        want = headline[row["group"]]
        assert row["recommended"]["regret"] == want["recommended_result"]["regret"]
        assert row["default"]["mrr"] == want["default_result"]["mrr"]
    assert entry["golden_counts"]["curated"] == entry["golden_counts"]["total"] > 0


def test_a_sweep_keeps_every_cell_and_an_unknown_cost(tmp_path: Path) -> None:
    document = _document("default")
    document["configs"] = document["configs"][:2]
    document["configs"][0]["cost"] = {"per_query_usd": None, "total_usd": None}
    _write(tmp_path, "default", document)
    sweep = committed.build_report(committed.load_committed(tmp_path))["sweeps"][0]
    assert sweep["cells"] == 2 and sweep["failed_cells"] == 0
    assert sweep["configs"][0]["cost"]["per_query_usd"] is None


def test_the_held_out_comparison_is_the_committed_one(built: dict[str, Any]) -> None:
    want = json.loads((RESULTS / "heldout_comparison.json").read_text(encoding="utf-8"))
    got = built["holdout_comparison"]
    arms = {a["key"]: a for a in got["arms"]}
    differences = {d["against"]: d for d in got["differences"]}
    for key, arm in want["arms"].items():
        assert arms[key]["mean_mrr"] == arm["mean_mrr"]
        assert arms[key]["mean_regret"] == arm["mean_regret"]
    for against, difference in want["differences"].items():
        assert differences[against]["mean"] == difference["mean"]
        assert differences[against]["verdict"] == difference["verdict"]
        assert differences[against]["interval_groups"] == difference["interval_groups"]
    assert got["groups_recommending_default"] == want["groups_recommending_default"]


def test_the_contextual_arms_mark_too_few_misses(built: dict[str, Any]) -> None:
    for entry in built["contextual"]:
        arms = _document(entry["source"])["comparison"]["arms"]
        assert [a["too_few_misses"] for a in entry["arms"]] == [
            a["baseline"]["missed_items@20"] < 5 for a in arms
        ]


def test_the_newest_document_per_embedder_and_rules_wins(tmp_path: Path) -> None:
    old, new = _document("calibration_bge_v3"), _document("calibration_bge_v3")
    old["environment"]["generated_at"] = "2020-01-01T00:00:00+00:00"
    _write(tmp_path, "calibration_z_old", old)
    _write(tmp_path, "calibration_a_new", new)
    _write(tmp_path, "calibration_other_rules", _document("calibration_bge_v2"))
    got = committed.build_report(committed.load_committed(tmp_path))["calibrations"]
    assert [c["source"] for c in got] == ["calibration_a_new", "calibration_other_rules"]


@pytest.mark.parametrize(
    "broken",
    [
        "{not json",
        "[1, 2]",
        '{"kind": "calibration"}',
        '{"kind": "something_else"}',
        '{"configs": [], "environment": {}}',
        '{"kind": "backend_parity", "environment": {"embedding_providers": {}}}',
        '{"value": NaN}',
    ],
)
def test_a_document_that_does_not_fit_is_named_and_the_rest_served(
    tmp_path: Path, broken: str
) -> None:
    shutil.copytree(RESULTS / "parity", tmp_path / "parity")
    _write(tmp_path, "broken", broken)
    (tmp_path / "heldout_comparison.json").write_text("{", encoding="utf-8")
    got = committed.build_report(committed.load_committed(tmp_path))
    assert got["unreadable"] == ["broken", "heldout_comparison.json"]
    assert [p["source"] for p in got["parity"]] == ["parity"]
    assert got["holdout_comparison"] is None


def test_no_held_out_directory_gives_an_empty_list(tmp_path: Path) -> None:
    shutil.copytree(RESULTS / "calibration_v3", tmp_path / "calibration_v3")
    got = committed.build_report(committed.load_committed(tmp_path))
    assert got["holdout"] == [] and got["holdout_comparison"] is None
    assert len(got["calibrations"]) == 1


def test_a_held_out_document_is_never_in_sample(tmp_path: Path) -> None:
    shutil.copytree(RESULTS / "heldout_bge", tmp_path / "calibration_renamed")
    got = committed.build_report(committed.load_committed(tmp_path))
    assert got["calibrations"] == [] and len(got["holdout"]) == 1


def test_nothing_committed_loads_nothing(tmp_path: Path) -> None:
    assert committed.load_committed(tmp_path / "missing") == []


# -- review F4: the stub mark, per cell --------------------------------------------------------


@pytest.mark.parametrize(
    ("config", "llm", "want"),
    [
        # Written before cells recorded who scored them: the specification decides.
        ({"reranker": {"name": "llm_pointwise"}}, "fake", True),
        ({"reranker": {"name": "llm"}}, "fake", True),
        ({"reranker": {"name": "cascade", "parameters": {}}}, "fake", True),
        (
            {"reranker": {"name": "cascade", "parameters": {"stages": [{"method": "bm25"}]}}},
            "fake",
            False,
        ),
        (
            {"reranker": {"name": "contextual", "parameters": {"base": "llm_listwise"}}},
            "fake",
            True,
        ),
        (
            {
                "reranker": {
                    "name": "lost_in_middle",
                    "parameters": {"pre_reranker": {"method": "cascade"}},
                }
            },
            "fake",
            True,
        ),
        ({"retriever": {"name": "hyde"}, "reranker": {"name": "none"}}, "fake", True),
        ({"retriever": {"name": "hybrid"}, "reranker": {"name": "bm25"}}, "fake", False),
        ({"reranker": {"name": "llm_pointwise"}}, "anthropic", False),
        ({"reranker": {"name": "llm_pointwise"}}, None, False),
        ({}, "fake", False),
        # Recorded: that decides, whatever the specification says.
        ({"reranker": {"name": "cascade"}, "scored_by": ["retrivex"]}, "fake", False),
        ({"reranker": {"name": "bm25"}, "scored_by": ["fake"]}, "fake", True),
        ({"reranker": {"name": "llm_pointwise"}, "scored_by": ["anthropic"]}, "anthropic", False),
    ],
)
def test_the_stub_mark_of_a_cell(config: dict[str, Any], llm: str | None, want: bool) -> None:
    assert committed.stub_llm(config, llm) is want


def test_the_report_says_per_cell_whether_the_stub_scored_it(built: dict[str, Any]) -> None:
    """The committed sweep records no provider per cell and still loads."""
    configs = _document("default")["configs"]
    assert not any("scored_by" in c for c in configs)
    served = built["sweeps"][0]["configs"]
    assert [c["stub_llm"] for c in served] == [
        c["reranker"]["name"] == "llm_pointwise" for c in configs
    ]
    assert any(c["stub_llm"] for c in served)
