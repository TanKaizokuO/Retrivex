"""Review A7, the HIGH findings: a sweep is bounded by counting, and evidence quotes are resolved
with each document normalised once, off the event loop. Nothing here runs the full attack: the
expensive function is asserted not called, or called once per document.

covers: X-BEN-01, X-BEN-02, X-BEN-03
"""

import random
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from retrivex.bench import golden, synth
from retrivex.bench.config import SweepSpec, load_sweep
from retrivex.bench.golden import GoldenItem, Resolution, Span
from retrivex.errors import AppError
from retrivex.providers.llm.fake import FakeLLM
from retrivex.schemas.evaluations import BenchmarkCreate
from retrivex.services import dataset_service

ROOT = Path(__file__).resolve().parents[3]
SWEEPS = sorted((ROOT / "bench" / "sweeps").glob("*.json"))


def _benchmark(sweep: dict[str, Any]) -> BenchmarkCreate:
    return BenchmarkCreate.model_validate({"dataset_id": str(uuid.uuid4()), "sweep": sweep})


def _sweep(chunkers: int, retrievers: int, **extra: Any) -> dict[str, Any]:
    return {
        "chunkers": [
            {"method": "fixed", "chunk_size": 100 + i, "overlap": 0} for i in range(chunkers)
        ],
        "retrievers": [f"r{i}" for i in range(retrievers)],
        **extra,
    }


# -- finding 1: sweep size ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "sweep",
    [
        _sweep(1000, 1000),
        _sweep(201, 1),
        _sweep(1, 1, rerankers=["none"] * 500),
        # one huge axis beside an empty one is still refused before its elements are built
        {"chunkers": [], "retrievers": ["semantic"] * 100_000},
        # few cells, but every one would serialise a huge parameter block
        _sweep(1, 2, rerankers=[{"name": "bm25", "parameters": {"x": "y" * 100_000}}]),
    ],
    ids=["1000x1000", "201-cells", "rerankers", "empty-axis", "huge-parameters"],
)
def test_an_oversized_sweep_is_refused_before_any_cell_is_built(
    monkeypatch: pytest.MonkeyPatch, sweep: dict[str, Any]
) -> None:
    built: list[int] = []

    def configs(self: SweepSpec) -> Any:
        built.append(1)
        return iter(())

    monkeypatch.setattr(SweepSpec, "configs", configs)
    with pytest.raises(ValidationError, match="sweep"):
        _benchmark(sweep)
    assert built == []


def test_a_sweep_at_the_limit_is_accepted() -> None:
    body = _benchmark(_sweep(20, 10))
    assert body.sweep is not None and body.sweep.size == 200


@pytest.mark.parametrize("path", SWEEPS, ids=lambda p: p.stem)
def test_committed_sweeps_load_for_the_cli_and_fit_the_product_limits(path: Path) -> None:
    assert SWEEPS
    spec = load_sweep(path)
    assert _benchmark(spec.model_dump(mode="json")).sweep == spec


# -- finding 2: evidence quotes -----------------------------------------------------------------


def _reference(items: list[GoldenItem], texts: dict[str, str]) -> Resolution:
    """`resolve_items` as it was at 8c02fd0: every quote normalises its document again."""
    out: list[GoldenItem] = []
    unresolved: list[tuple[str, int]] = []
    ambiguous: list[tuple[str, int]] = []
    for item in items:
        text = texts.get(item.doc or "")
        spans: list[Span] = []
        for index, quote in enumerate(item.evidence):
            span = None
            if text is not None:
                haystack, offsets = golden.normalize_with_map(text)
                needle = golden.normalize_with_map(quote)[0]
                found = haystack.find(needle) if needle else -1
                if found >= 0:
                    end = offsets[found + len(needle) - 1] + 1
                    span = Span(doc=item.doc or "", start=offsets[found], end=end)
                if needle and sum(haystack.startswith(needle, i) for i in range(len(haystack))) > 1:
                    ambiguous.append((item.id, index))
            if span is None:
                unresolved.append((item.id, index))
            else:
                spans.append(span)
        out.append(item.model_copy(update={"spans": spans}))
    return Resolution(items=out, unresolved=unresolved, ambiguous=ambiguous)


def test_resolution_is_unchanged_on_random_texts_and_quotes() -> None:
    rng = random.Random(7)
    pieces = ["a", "b", "ab", " ", "  ", "\n", "\t", "\u00a0", "é", "."]
    for _ in range(150):
        texts = {
            name: "".join(rng.choices(pieces, k=rng.randint(0, 200))) for name in ("x.md", "y.md")
        }
        items = []
        for number in range(6):
            doc = rng.choice(["x.md", "y.md", "missing.md"])
            quotes = []
            for _ in range(rng.randint(0, 3)):
                text = texts.get(doc, "")
                start = rng.randint(0, max(len(text) - 30, 0))
                cut = text[start : start + rng.randint(25, 60)]
                if len(cut.strip()) < 25 or rng.random() < 0.2:
                    cut = "".join(rng.choices(["a", "b", " "], k=80))
                if len(cut.strip()) >= 25:
                    quotes.append(cut.replace(" ", "\n ") if rng.random() < 0.3 else cut)
            items.append(
                GoldenItem(
                    id=f"i{number}",
                    group="g",
                    question="q?",
                    evidence=quotes,
                    doc=doc if quotes else None,
                )
            )
        assert golden.resolve_items(items, texts) == _reference(items, texts)


def test_resolution_is_unchanged_on_the_committed_golden_set() -> None:
    items = golden.load_golden(ROOT / "samples" / "golden" / "acme.jsonl")
    texts = golden.load_corpus_texts(ROOT / "samples" / "corpus")
    result = golden.resolve_items(items, texts)
    assert result.ok and result == _reference(items, texts)


def _count_normalisations(monkeypatch: pytest.MonkeyPatch, texts: dict[str, str]) -> list[str]:
    """Every call of `normalize_with_map` on a whole document, by name."""
    names = {text: name for name, text in texts.items()}
    seen: list[str] = []
    real = golden.normalize_with_map

    def spy(text: str) -> tuple[str, list[int]]:
        if text in names:
            seen.append(names[text])
        return real(text)

    monkeypatch.setattr(golden, "normalize_with_map", spy)
    return seen


def test_each_document_is_normalised_once_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    quote = "The server listens on port 7420 by default."
    texts = {"a.md": f"Intro.\n{quote}\n", "b.md": f"Other.\n{quote}\nMore.\n"}
    seen = _count_normalisations(monkeypatch, texts)
    items = [
        GoldenItem(id=f"i{n}", group="g", question="q?", evidence=[quote, quote], doc=doc)
        for n, doc in enumerate(["a.md", "b.md"] * 25)
    ]
    result = golden.resolve_items(items, texts)
    assert result.ok and sorted(seen) == ["a.md", "b.md"]


async def test_synthesis_normalises_each_document_once(monkeypatch: pytest.MonkeyPatch) -> None:
    services = [
        ["Alpha", "Bravo", "Charlie", "Delta", "Echo"],
        ["Foxtrot", "Golfing", "Hotels", "Indigo", "Juliett"],
    ]
    texts = {
        f"d{n}.md": "\n".join(
            f"The {word} service of Acme listens on port {7000 + i} by default."
            for i, word in enumerate(words)
        )
        + "\n"  # so that a passage (stripped) is not mistaken for its document
        for n, words in enumerate(services)
    }
    seen = _count_normalisations(monkeypatch, texts)
    result = await synth.generate_with_llm(FakeLLM(), texts, 4)
    assert len(result.items) == 4 and sorted(seen) == ["d0.md", "d1.md"]
    seen.clear()
    assert len(synth.generate_offline(texts, 4)) == 4
    assert sorted(seen) == ["d0.md", "d1.md"]


@pytest.mark.parametrize(
    "evidence",
    [["a quote of thirty-two characters"] * 21, ["x" * 4001]],
    ids=["too-many-quotes", "quote-too-long"],
)
async def test_evidence_over_the_limits_is_refused_before_any_work(
    monkeypatch: pytest.MonkeyPatch, evidence: list[str]
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(golden, "normalize_with_map", lambda t: calls.append(t) or (t, []))
    item = GoldenItem(id="i", group="g", question="q?", evidence=evidence, doc="a.md")
    with pytest.raises(AppError, match="evidence"):
        await dataset_service.prepare_items(None, None, [item])  # type: ignore[arg-type]
    assert calls == []


async def test_quotes_are_resolved_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    quote = "The server listens on port 7420 by default."
    threads: list[threading.Thread] = []
    real = golden.normalize_with_map

    def spy(text: str) -> tuple[str, list[int]]:
        threads.append(threading.current_thread())
        return real(text)

    class Session:
        async def execute(self, statement: Any) -> SimpleNamespace:
            row = {"id": uuid.uuid4(), "original_filename": "a.md", "extracted_text": quote}
            columns = [c.name for c in statement.selected_columns]
            return SimpleNamespace(all=lambda: [tuple(row[c] for c in columns)])

    monkeypatch.setattr(golden, "normalize_with_map", spy)
    item = GoldenItem(id="i", group="g", question="q?", evidence=[quote], doc="a.md")
    rows, unresolved = await dataset_service.prepare_items(
        Session(),  # type: ignore[arg-type]
        uuid.uuid4(),
        [item],
    )
    assert unresolved == [] and rows[0]["spans"]
    assert threads and threading.main_thread() not in threads
