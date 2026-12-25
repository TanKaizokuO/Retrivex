"""The one GitHub workflow stays small: it never runs on a push, can only read the repository, has
a time limit and runs no action that can change under the same name."""

import re

from retrivex.docs_sync import ROOT

WORKFLOWS = ROOT / ".github" / "workflows"


def _lines() -> list[str]:
    """The workflow without comment lines and blank lines."""
    text = (WORKFLOWS / "check.yml").read_text(encoding="utf-8")
    return [
        line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")
    ]


def _block(key: str) -> list[str]:
    """The lines indented under a top-level `key:`."""
    lines = _lines()
    body: list[str] = []
    for line in lines[lines.index(f"{key}:") + 1 :]:
        if not line.startswith(" "):
            break
        body.append(line)
    return body


def test_there_is_only_the_one_workflow() -> None:
    assert [p.name for p in WORKFLOWS.iterdir()] == ["check.yml"]


def test_only_a_pull_request_or_a_person_starts_it() -> None:
    assert _block("on") == ["  pull_request:", "  workflow_dispatch:"]


def test_it_can_only_read_the_repository() -> None:
    assert _block("permissions") == ["  contents: read"]
    # No job or step widens them.
    assert sum(line.strip().startswith("permissions:") for line in _lines()) == 1
    assert not any("secrets." in line for line in _lines())


def test_every_job_stops_after_15_minutes() -> None:
    jobs = [line for line in _block("jobs") if re.fullmatch(r"  [A-Za-z0-9_-]+:", line)]
    limits = [line.strip() for line in _block("jobs") if "timeout-minutes:" in line]
    assert jobs and limits == ["timeout-minutes: 15"] * len(jobs)


def test_every_action_is_pinned_by_commit_with_its_version() -> None:
    uses = [line for line in _lines() if re.search(r"\buses:", line)]
    assert uses
    pinned = re.compile(r"\s*(- )?uses: [\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")
    assert [line for line in uses if not pinned.fullmatch(line)] == []


def test_it_runs_the_setup_and_the_checks() -> None:
    runs = [line.strip() for line in _lines() if "run:" in line]
    assert runs == ["- run: make setup NVM=", "- run: make check NVM="]
