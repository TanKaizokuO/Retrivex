"""The analysis patterns run on whole uploaded documents: none may backtrack without bound.

covers: F-ANL-02, F-ANL-03
"""

import time

import pytest

from retrivex.analysis.classify import _CODE_PATTERNS, classify
from retrivex.analysis.signals import code_line_mask, compute_signals

# Sizes at which the earlier patterns took several seconds or more; each call now takes
# milliseconds, so the limit is far from both.
LIMIT_SECONDS = 1.0

ADVERSARIAL = {
    "newlines": "\n" * 20_000 + "x",
    "space-newline": " \n" * 10_000 + "x",
    "crlf": "\r\n" * 10_000 + "x",
    "function-spaces": "function" + " " * 3_000 + "x",
    "def-letters": "def " + "a" * 80_000,
    "class-letters": "class " + "a" * 80_000,
    "let-letters": "let " + "a" * 100_000,
    "import-spaces": "import" + " " * 40_000,
    "import-name-spaces": "import x" + " " * 80_000 + "y",
    "return-spaces": "return" + " " * 50_000 + "x",
    "if-call-spaces": "if()" + " " * 50_000 + "x",
    "else-if-spaces": "else if" + " " * 40_000,
    "opening-quotes": "a " + "\u201c" * 40_000,
}


@pytest.mark.parametrize("text", ADVERSARIAL.values(), ids=ADVERSARIAL.keys())
def test_adversarial_input_is_analysed_quickly(text: str) -> None:
    start = time.perf_counter()
    signals = compute_signals(text)
    assert time.perf_counter() - start < LIMIT_SECONDS, "compute_signals"

    start = time.perf_counter()
    classify(text, signals)
    assert time.perf_counter() - start < LIMIT_SECONDS, "classify"


@pytest.mark.parametrize(
    ("pattern", "text", "expected"),
    [
        (0, "x\n\n  async\n\ndef main\n\n():", True),
        (0, "a def f(", False),
        (1, "\n\n export\n\nasync function\n\n*\n\ngen\n\n(", True),
        (1, "function (", True),
        (1, "function a b(", False),
        (2, "\n\nexport const\n\nname: T = 1", True),
        (2, "let a\n= 1", False),
        (3, "\n\nclass\n\nFoo(Base):  \r\nbody", True),
        (3, "interface A {\n\n\n", True),
        (3, "class Foo: pass", False),
        (4, "from\n\na.b\n\nimport\n\n c", True),
        (4, "  import os\nx = 1", True),
        (4, "import a as b ; \r\nrest", True),
        (4, "import\n\n  { a } from 'b'", True),
        (4, "import os now", False),
        (4, "import { a }\nfrom 'b'", False),
        (5, "x)\n\n=>\n\n{", True),
        (5, "\n\n  #include\n\n<a.h>", True),
        (5, "\n\n  public\n\nstatic\n\nvoid", True),
    ],
)
def test_classify_code_patterns_match_across_blank_lines(
    pattern: int, text: str, expected: bool
) -> None:
    assert bool(_CODE_PATTERNS[pattern].search(text)) is expected


@pytest.mark.parametrize(
    ("line", "is_code"),
    [
        ("import os, sys ;  ", True),
        ("import os now", False),
        ("import   x from 'y'", True),
        ("function * gen (a) {", True),
        ("def   f(x):  ", True),
        ("return ;  ", True),
        ("return  value + 1;  ", True),
        ("return to the office", False),
        ("if (ready)  {  ", True),
        ("else   if ready :", True),
        ("else if:", True),
        ("} else {", True),
        ("else ifready:", False),
        ("else if ready : go", False),
    ],
)
def test_code_lines_are_unchanged(line: str, is_code: bool) -> None:
    assert code_line_mask([line]) == [is_code]


def test_code_split_across_blank_lines_is_still_code() -> None:
    text = "import os\n\n\ndef main():\n\n    return 0;\n"
    assert compute_signals(text)["code_ratio"] == 0.5
    assert classify(text).doc_type == "code"


@pytest.mark.parametrize(
    ("line", "is_dialogue"),
    [
        ('  "Where are you going?', True),
        ('Then "wait," she said', True),
        ("Then \u201cwait,\u201d she quietly said", True),
        ("A \u201c \u201cwait,\u201d he said", True),
        ('A "b \u201cwait,\u201d he said', True),
        ('"one" then \u201cwait!\u201d  Ann cried', True),
        ("A \u201cno\u201d he said", False),
        ("A \u201ca,\u201d he said", False),
    ],
)
def test_dialogue_lines_are_unchanged(line: str, is_dialogue: bool) -> None:
    assert compute_signals(line)["dialogue_ratio"] == (1.0 if is_dialogue else 0.0)
