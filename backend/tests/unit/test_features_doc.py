"""`docs/features.md` lists every feature ID, and `feature-coverage.sh` checks tests against it."""

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FEATURES = ROOT / "docs" / "features.md"
SCRIPT = ROOT / "scripts" / "feature-coverage.sh"
ROW = re.compile(r"^\| ([FX]-[A-Z]+-\d+) \| [^|]+ \| ([^|]+) \| ([^|]+) \|$", re.MULTILINE)
DEFERRED = {
    *(f"F-RET-{n:02d}" for n in (7, 8, 10, 12, 13, 14, 15, 16)),
    *("F-RRK-04", "F-RRK-09", "F-CHK-13", "F-UI-18", "F-UI-29"),
}


def statuses() -> dict[str, str]:
    rows = ROW.findall(FEATURES.read_text())
    assert len(rows) == len({row[0] for row in rows}), "an ID is listed twice"
    return {identifier: status for identifier, status, _ in rows}


def coverage(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env={**os.environ, "STRICT": "0", **env},
        check=False,
        timeout=60,
    )


def test_lists_the_inventory_of_the_specification_and_the_new_ids() -> None:
    spec = ROOT / "Retrivex-FEATURE_SPEC.md"
    if not spec.exists():
        pytest.skip("the specification is not part of this copy")
    inventory = spec.read_text().splitlines()[198:406]
    plan = (ROOT / "BUILD_PLAN.md").read_text()
    expected = {m[1] for line in inventory if (m := re.match(r"\| (F-[A-Z]+-\d+) ", line))}
    expected |= set(re.findall(r"^\| (X-[A-Z]+-\d+) ", plan, re.MULTILINE))
    assert set(statuses()) == expected


def test_every_status_is_known_and_explained() -> None:
    found = statuses()
    assert set(found.values()) <= {"built", "partly", "not built (deferred)"}
    assert {i for i, s in found.items() if s == "not built (deferred)"} == DEFERRED
    notes = FEATURES.read_text().split("## Partly built")[1].split("\n## ")[0]
    partly = {i for i, s in found.items() if s == "partly"}
    assert set(re.findall(r"^- \*\*([FX]-[A-Z]+-\d+)\*\*", notes, re.MULTILINE)) == partly


def test_every_feature_that_is_not_deferred_has_a_tagged_test() -> None:
    done = coverage("--strict")
    assert done.returncode == 0, done.stdout + done.stderr


def test_strict_fails_on_an_untagged_id_and_ignores_a_deferred_one(tmp_path: Path) -> None:
    listing = tmp_path / "features.md"
    listing.write_text(
        "| F-AAA-01 | Tagged | built | P01 |\n"
        "| F-AAA-02 | Untagged | partly | P01 |\n"
        "| F-AAA-03 | Later | not built (deferred) | L1 |\n"
    )
    tests = tmp_path / "tests"
    tests.mkdir()
    # Split so that the real run over this directory does not read it as a tag.
    (tests / "test_one.py").write_text("# covers" + ": F-AAA-01\n")
    env = {"FEATURES": str(listing), "TEST_DIRS": str(tests)}

    plain = coverage(**env)
    strict = coverage("--strict", **env)

    assert plain.returncode == 0
    assert strict.returncode == 1
    assert strict.stdout.splitlines()[-2:] == ["-- uncovered --", "F-AAA-02"]
    assert "(deferred: 1)" in strict.stdout


def test_an_unreadable_list_is_an_error(tmp_path: Path) -> None:
    done = coverage(FEATURES=str(tmp_path / "missing.md"))
    assert done.returncode == 1
    assert "no feature IDs" in done.stderr
