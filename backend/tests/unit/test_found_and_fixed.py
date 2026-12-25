"""`docs/found-and-fixed.md` covers the fifteen problems, and every test it names exists."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DOC = (ROOT / "docs" / "found-and-fixed.md").read_text()
REFERENCE = re.compile(r"`((?:backend/tests|frontend/src)/[^`:]+)::([^`]+)`")


def declared(path: str, name: str) -> bool:
    """Whether the file holds a test of that name: a function in Python, a title in Vitest."""
    file = ROOT / path
    if not file.is_file():
        return False
    escaped = re.escape(name)
    if path.endswith(".py"):
        pattern = rf"^(?:async )?def {escaped}\("
    else:
        pattern = rf"^\s*(?:it|test)\(\s*\"{escaped}\""
    return re.search(pattern, file.read_text(), re.MULTILINE) is not None


def test_every_named_test_exists() -> None:
    named = REFERENCE.findall(DOC)
    assert len(named) == DOC.count("::"), "a reference is not written as `file::test name`"
    assert [f"{path}::{name}" for path, name in named if not declared(path, name)] == []


def test_all_fifteen_problems_have_a_proving_test() -> None:
    first = DOC.split("## The fifteen problems")[1].split("## Found in our own rebuild")[0]
    sections = re.split(r"^### (\d+)\. ", first, flags=re.MULTILINE)[1:]
    assert [int(n) for n in sections[::2]] == list(range(1, 16))
    assert all(REFERENCE.search(body) for body in sections[1::2])


def test_each_finding_of_the_rebuild_names_a_test() -> None:
    findings = re.split(r"^### ", DOC.split("## Found in our own rebuild")[1], flags=re.MULTILINE)
    assert 10 <= len(findings[1:]) <= 15
    assert all(REFERENCE.search(body) for body in findings[1:])
