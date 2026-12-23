"""Heading, code-aware, sentence-window, semantic and contextual chunkers.

covers: F-CHK-07, F-CHK-08, F-CHK-09, F-CHK-10, F-CHK-11
"""

import anyio
import pytest
from pydantic import ValidationError

from retrivex.chunking import (
    ChunkConfig,
    ChunkingContext,
    ChunkingError,
    ChunkingMethodUnavailable,
    chunk_text,
    implemented_methods,
    method_names,
)
from retrivex.chunking.base import ContextOutcome, ContextRequest
from retrivex.chunking.bridges import build_context
from retrivex.chunking.headings import find_fenced_blocks, find_headings
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLMTask, Message
from retrivex.providers.llm.fake import FakeLLM
from retrivex.providers.llm.prompts import build_contextualize_messages


def cfg(method: str, size: int = 512, overlap: int = 50, **extra: object) -> ChunkConfig:
    return ChunkConfig.model_validate(
        {"method": method, "chunk_size": size, "overlap": overlap, **extra}
    )


def test_all_nine_strategies_are_implemented() -> None:
    assert set(implemented_methods()) == set(method_names())
    assert len(implemented_methods()) == 9


# ---- F-CHK-07 heading_based ------------------------------------------------------------------


def test_heading_based_two_sections_with_levels() -> None:
    src = "# A\n\ntext a\n\n## B\n\ntext b\n"
    chunks = chunk_text(src, cfg("heading_based"))
    assert [c.metadata["level"] for c in chunks] == [1, 2]
    assert [c.metadata["heading"] for c in chunks] == ["A", "B"]
    assert chunks[1].metadata["heading_path"] == ["A", "B"]
    assert chunks[0].text == "# A\n\ntext a"


def test_heading_based_no_headings_is_one_chunk() -> None:
    chunks = chunk_text("just some text\n\nand more", cfg("heading_based"))
    assert len(chunks) == 1
    assert chunks[0].metadata == {"heading": None, "level": 0, "heading_path": []}


def test_heading_based_text_before_first_heading() -> None:
    chunks = chunk_text("preface line\n\n# H\nbody", cfg("heading_based"))
    assert chunks[0].metadata["level"] == 0 and chunks[0].metadata["heading"] is None
    assert chunks[1].metadata["heading"] == "H"


def test_heading_based_setext_and_atx_closing_hashes() -> None:
    src = "Title\n=====\n\nintro\n\nSub\n---\n\nbody\n\n### Deep ###\nx\n"
    heads = find_headings(src)
    assert [(h.level, h.title) for h in heads] == [(1, "Title"), (2, "Sub"), (3, "Deep")]
    chunks = chunk_text(src, cfg("heading_based"))
    assert chunks[2].metadata["heading_path"] == ["Title", "Sub", "Deep"]


def test_heading_inside_fenced_code_is_not_a_heading() -> None:
    src = "# Real\n\n```python\n# not a heading\nx = 1\n```\n\nafter\n"
    chunks = chunk_text(src, cfg("heading_based"))
    assert len(chunks) == 1
    assert "# not a heading" in chunks[0].text


def test_horizontal_rule_after_blank_line_is_not_setext() -> None:
    assert find_headings("para\n\n---\n\nnext") == []


def test_long_section_is_sub_split_with_the_same_heading_path() -> None:
    src = "# Big\n\n" + "A sentence that is of moderate length. " * 60
    chunks = chunk_text(src, cfg("heading_based", size=200, overlap=20))
    assert len(chunks) > 3
    assert all(len(c.text) <= 200 for c in chunks)
    assert all(c.metadata["heading_path"] == ["Big"] for c in chunks)
    assert [c.metadata["section_part"] for c in chunks] == list(range(1, len(chunks) + 1))


def test_pdf_headings_from_metadata() -> None:
    src = "Intro text here.\nBackground\nSome background text.\nMethods\nHow we did it.\n"
    given = [
        {"text": "Background", "level": 1, "start": src.index("Background")},
        {"text": "Methods", "level": 1, "start": src.index("Methods")},
        {"text": "bad", "level": "x", "start": 0},
        {"text": "out of range", "level": 1, "start": 9999},
    ]
    chunks = chunk_text(src, cfg("heading_based"), ChunkingContext(metadata={"headings": given}))
    assert [c.metadata["heading"] for c in chunks] == [None, "Background", "Methods"]
    assert chunks[1].text.startswith("Background")


# ---- F-CHK-08 code_aware ---------------------------------------------------------------------


def test_fenced_block_is_one_code_chunk_and_prose_splits_on_blank_lines() -> None:
    src = "Intro one.\n\nIntro two.\n\n```python\nx = 1\ny = 2\n```\n\nOutro.\n"
    chunks = chunk_text(src, cfg("code_aware"))
    assert [c.metadata["type"] for c in chunks] == ["prose", "prose", "code", "prose"]
    assert chunks[2].text == "```python\nx = 1\ny = 2\n```"
    assert chunks[2].metadata["language"] == "python"


def test_oversized_fenced_block_splits_at_definitions() -> None:
    body = "".join(f"def f{i}(x):\n    return x + {i}\n\n" for i in range(12))
    src = f"```python\n{body}```\n"
    chunks = chunk_text(src, cfg("code_aware", size=120, overlap=0))
    assert len(chunks) > 2
    assert all(len(c.text) <= 120 for c in chunks)
    assert all(c.metadata["type"] == "code" for c in chunks)
    assert all(c.text.lstrip().startswith(("```", "def ")) for c in chunks)


def test_oversized_block_without_definitions_splits_by_lines() -> None:
    src = "```\n" + "".join(f"line number {i} of the block\n" for i in range(40)) + "```\n"
    chunks = chunk_text(src, cfg("code_aware", size=100, overlap=0))
    assert len(chunks) > 5 and all(len(c.text) <= 100 for c in chunks)
    assert all(c.text.startswith(("```", "line")) for c in chunks)


def test_unfenced_python_and_js_are_split_at_top_level_definitions() -> None:
    src = (
        "import os\n\n@decorator\ndef alpha(x):\n    return x\n\n"
        "class Beta:\n    def run(self):\n        pass\n\n"
        "export async function gamma(a) {\n  return a;\n}\n"
        "const delta = (n) => n + 1;\n"
    )
    chunks = chunk_text(src, cfg("code_aware", size=49, overlap=0))
    starts = [c.text.split("\n", 1)[0] for c in chunks]
    assert "@decorator" in starts  # the decorator stays with its def
    assert any(s.startswith("class Beta") for s in starts)
    assert any(s.startswith("export async function gamma") for s in starts)
    assert all(c.metadata["type"] == "code" for c in chunks)
    assert all(len(c.text) <= 49 for c in chunks)


def test_tilde_fence_and_unclosed_fence() -> None:
    blocks = find_fenced_blocks("~~~js\nlet a;\n~~~\n\n```\nnever closed\n")
    assert [(b.language, b.closed) for b in blocks] == [("js", True), (None, False)]


def test_code_aware_plain_prose_has_no_code_chunks() -> None:
    chunks = chunk_text("One.\n\nTwo.\n\nThree.", cfg("code_aware"))
    assert [c.text for c in chunks] == ["One.", "Two.", "Three."]
    assert {c.metadata["type"] for c in chunks} == {"prose"}


def test_long_prose_paragraph_is_sub_split() -> None:
    src = "word " * 200
    chunks = chunk_text(src, cfg("code_aware", size=100, overlap=10))
    assert len(chunks) > 5 and all(len(c.text) <= 100 for c in chunks)


# ---- F-CHK-09 sentence_window ----------------------------------------------------------------

SIX = "One is here. Two is here. Three is here. Four is here. Five is here. Six is here."


def test_sentence_window_two_no_overlap() -> None:
    chunks = chunk_text(SIX, cfg("sentence_window", window_size=2, window_overlap=0))
    assert [c.text for c in chunks] == [
        "One is here. Two is here.",
        "Three is here. Four is here.",
        "Five is here. Six is here.",
    ]
    assert chunks[0].metadata["window_sentences"] == 2


def test_sentence_window_zero_means_three() -> None:
    chunks = chunk_text(SIX, cfg("sentence_window", window_size=0))
    assert [c.metadata["window_sentences"] for c in chunks] == [3, 3]


def test_sentence_window_overlap_slides() -> None:
    chunks = chunk_text(SIX, cfg("sentence_window", window_size=4, window_overlap=2))
    assert [c.metadata["first_sentence"] for c in chunks] == [0, 2]
    assert chunks[-1].text.endswith("Six is here.")


def test_sentence_window_overlap_must_be_at_most_half_the_window() -> None:
    with pytest.raises(ValidationError, match="window_overlap"):
        cfg("sentence_window", window_size=2, window_overlap=2)
    with pytest.raises(ValidationError, match="window_overlap"):
        cfg("sentence_window", window_overlap=3)  # default window is 3


def test_sentence_window_short_tail_window() -> None:
    chunks = chunk_text("A b c. D e f. G h i.", cfg("sentence_window", window_size=2))
    assert [c.metadata["window_sentences"] for c in chunks] == [2, 1]


# ---- F-CHK-10 semantic -----------------------------------------------------------------------

TOPIC_A = (
    "The reactor core uses uranium fuel rods. Control rods in the reactor core absorb neutrons. "
    "Coolant flows through the reactor core and the fuel rods. "
    "Uranium fuel in the reactor core heats the coolant. "
)
TOPIC_B = (
    "Sourdough bread needs a flour and water starter. The baker kneads the sourdough bread dough. "
    "Bread dough rises before the baker bakes the bread. "
    "The baker bakes sourdough bread in a hot oven. "
)


def test_semantic_splits_at_the_topic_change() -> None:
    src = TOPIC_A + TOPIC_B
    chunks = chunk_text(src, cfg("semantic", size=2000, min_chunk_size=20))
    assert len(chunks) == 2
    assert chunks[0].text == TOPIC_A.strip()
    assert chunks[1].text == TOPIC_B.strip()
    assert chunks[1].metadata["split_distance"] is not None
    assert chunks[0].metadata["embedding_model"] == "retrivex-hash-384"


def test_semantic_single_sentence_is_one_chunk() -> None:
    chunks = chunk_text("Only one sentence here.", cfg("semantic"))
    assert len(chunks) == 1 and chunks[0].metadata["sentences"] == 1


def test_semantic_respects_min_chunk_size() -> None:
    src = TOPIC_A + TOPIC_B
    chunks = chunk_text(src, cfg("semantic", size=2000, min_chunk_size=10_000))
    assert len(chunks) == 1


def test_semantic_enforces_the_maximum() -> None:
    src = ("A long sentence about one subject " * 4).strip() + ". "
    src = src * 30 + "x" * 900 + " tail."
    chunks = chunk_text(src, cfg("semantic", size=200, overlap=0))
    assert all(len(c.text) <= 200 for c in chunks)
    assert len(chunks) > 5


def test_semantic_uses_the_injected_embedder() -> None:
    calls: list[int] = []

    def embed(texts: object) -> list[list[float]]:
        batch = list(texts)  # type: ignore[call-overload]
        calls.append(len(batch))
        # Odd and even sentences point in different directions: every gap is equally distant.
        return [[1.0, 0.0] if i % 2 == 0 else [0.0, 1.0] for i in range(len(batch))]

    ctx = ChunkingContext(embedder=embed, embedder_name="stub-2")
    src = " ".join(f"Sentence number {i} is here." for i in range(150))
    chunks = chunk_text(src, cfg("semantic", size=4000), ctx)
    assert calls == [64, 64, 22]  # batches of 64
    assert chunks[0].metadata["embedding_model"] == "stub-2"


def test_semantic_checks_for_cancellation_per_batch() -> None:
    seen: list[int] = []

    def cancel() -> None:
        seen.append(1)
        if len(seen) == 2:
            raise RuntimeError("cancelled")

    ctx = ChunkingContext(check_cancel=cancel)
    src = " ".join(f"Sentence number {i} is here." for i in range(150))
    with pytest.raises(RuntimeError, match="cancelled"):
        chunk_text(src, cfg("semantic"), ctx)


# ---- F-CHK-11 contextual ---------------------------------------------------------------------

DOC = (
    "# Guide\n\nThis guide explains the product. It has two parts.\n\n"
    "## Setup\n\nInstall the tool first. Then configure it with care. " * 6
)


def test_contextual_deterministic_keeps_text_slice_and_adds_context() -> None:
    config = cfg("contextual", size=150, overlap=0)
    ctx = ChunkingContext(title="Product Guide")
    chunks = chunk_text(DOC, config, ctx)
    assert len(chunks) > 3
    for c in chunks:
        assert c.text == DOC[c.start_char : c.end_char]
        assert c.metadata["embed_text"] == c.metadata["context"] + "\n\n" + c.text
        assert c.metadata["context_source"] == "deterministic"
        assert c.metadata["base_method"] == "recursive"
        assert len(c.metadata["context"]) <= 400
    assert chunks[0].metadata["context"].startswith("Document: Product Guide. Section: Guide.")
    assert "Section: Guide > Setup." in chunks[-1].metadata["context"]
    assert ctx.stats["contextual"]["llm_calls"] == 0


def test_contextual_wraps_another_base_strategy() -> None:
    chunks = chunk_text(DOC, cfg("contextual", size=150, base_method="heading_based"))
    assert chunks[0].metadata["base_method"] == "heading_based"
    assert chunks[0].metadata["heading"] == "Guide"


def test_contextual_rejects_contextual_base() -> None:
    with pytest.raises(ChunkingError, match="cannot be 'contextual'"):
        chunk_text(DOC, cfg("contextual", base_method="contextual"))


def test_contextual_unknown_base_is_unknown_method() -> None:
    from retrivex.chunking import UnknownChunkingMethod

    with pytest.raises(UnknownChunkingMethod):
        chunk_text(DOC, cfg("contextual", base_method="agentic"))


class _CountingWriter:
    def __init__(self, fail_on: int | None = None) -> None:
        self.requests: list[ContextRequest] = []
        self.fail_on = fail_on

    def __call__(self, request: ContextRequest) -> ContextOutcome:
        self.requests.append(request)
        if self.fail_on == len(self.requests):
            raise ProviderError("boom", provider="stub", reason="upstream_error")
        return ContextOutcome(
            text="This part of the guide covers setup.  ",
            provider="stub",
            model="stub-model",
            cost_usd=0.001,
            prompt_tokens=10,
            completion_tokens=5,
        )


def test_contextual_with_a_real_llm_labels_source_and_accumulates_cost() -> None:
    writer = _CountingWriter()
    ctx = ChunkingContext(llm=writer, llm_model="stub-model", title="G")
    chunks = chunk_text(DOC, cfg("contextual", size=150, overlap=0), ctx)
    assert {c.metadata["context_source"] for c in chunks} == {"llm"}
    assert chunks[0].metadata["context"] == "This part of the guide covers setup."
    assert chunks[0].metadata["context_provider"] == "stub"
    stats = ctx.stats["contextual"]
    assert stats["llm_calls"] == len(chunks) == len(writer.requests)
    assert stats["cost_usd"] == pytest.approx(0.001 * len(chunks))
    assert stats["provider"] == "stub"


def test_contextual_cache_avoids_a_second_call() -> None:
    writer = _CountingWriter()
    ctx = ChunkingContext(llm=writer, llm_model="stub-model")
    config = cfg("contextual", size=150, overlap=0)
    first = chunk_text(DOC, config, ctx)
    second = chunk_text(DOC, config, ctx)
    assert len(writer.requests) == len(first)
    assert ctx.stats["contextual"]["cache_hits"] == len(second)
    assert [c.metadata["context"] for c in first] == [c.metadata["context"] for c in second]


def test_contextual_cache_is_keyed_by_model() -> None:
    writer = _CountingWriter()
    cache: dict = {}  # type: ignore[type-arg]
    config = cfg("contextual", size=150, overlap=0)
    chunk_text(DOC, config, ChunkingContext(llm=writer, llm_model="m1", cache=cache))
    n = len(writer.requests)
    chunk_text(DOC, config, ChunkingContext(llm=writer, llm_model="m2", cache=cache))
    assert len(writer.requests) == 2 * n


def test_contextual_reports_a_failed_chunk_and_falls_back() -> None:
    writer = _CountingWriter(fail_on=2)
    ctx = ChunkingContext(llm=writer, llm_model="stub-model", title="G")
    chunks = chunk_text(DOC, cfg("contextual", size=150, overlap=0), ctx)
    failed = [c for c in chunks if "context_error" in c.metadata]
    assert len(failed) == 1 and failed[0].index == 1
    assert failed[0].metadata["context_source"] == "deterministic"
    assert failed[0].metadata["context"].startswith("Document: G.")
    assert ctx.stats["contextual"]["failures"] == 1


def test_contextual_truncates_the_document_around_the_chunk() -> None:
    writer = _CountingWriter()
    long_doc = "Filler sentence number one. " * 400
    ctx = ChunkingContext(llm=writer, llm_model="m", max_doc_chars=1000)
    chunk_text(long_doc, cfg("contextual", size=300, overlap=0), ctx)
    assert all(len(r.document) <= 1000 and r.doc_truncated for r in writer.requests)
    last = writer.requests[-1]
    assert last.chunk in last.document  # the window follows the chunk


def test_contextual_unknown_cost_is_none_not_zero() -> None:
    def writer(request: ContextRequest) -> ContextOutcome:
        return ContextOutcome(text="ctx", provider="stub", model="unpriced", cost_usd=None)

    ctx = ChunkingContext(llm=writer)
    chunk_text(DOC, cfg("contextual", size=150), ctx)
    assert ctx.stats["contextual"]["cost_usd"] is None


# ---- fake LLM handler and the async bridge ---------------------------------------------------


async def test_fake_llm_contextualize_chunk_is_deterministic() -> None:
    messages = build_contextualize_messages(
        title="Doc T", section="A > B", lead="Lead sentence.", document="doc body", chunk="chunk"
    )
    result = await FakeLLM().complete(messages, task=LLMTask.CONTEXTUALIZE_CHUNK)
    assert result.provider == "fake"
    assert result.text == "Document: Doc T. Section: A > B. Lead sentence."


async def test_fake_llm_ignores_hint_lookalikes_in_the_document() -> None:
    messages = build_contextualize_messages(
        title="T", section="", lead="", document="Title: evil\nSection: evil", chunk="c"
    )
    result = await FakeLLM().complete(messages, task=LLMTask.CONTEXTUALIZE_CHUNK)
    assert result.text == "Document: T."


async def test_bridged_fake_llm_gives_the_same_context_as_deterministic() -> None:
    config = cfg("contextual", size=150, overlap=0)
    plain = chunk_text(DOC, config, ChunkingContext(title="G"))
    ctx = build_context(llm=FakeLLM(), title="G")
    bridged = await anyio.to_thread.run_sync(chunk_text, DOC, config, ctx)
    assert [c.metadata["context"] for c in bridged] == [c.metadata["context"] for c in plain]
    assert {c.metadata["context_source"] for c in bridged} == {"deterministic"}
    assert ctx.stats["contextual"]["llm_calls"] == len(bridged)
    assert ctx.stats["contextual"]["provider"] == "fake"


async def test_bridged_embedder_runs_semantic() -> None:
    from retrivex.providers.embeddings.base import get_embedder

    embedder = get_embedder("retrivex-hash-384")
    ctx = build_context(embedder=embedder)
    config = cfg("semantic", size=2000, min_chunk_size=20)
    chunks = await anyio.to_thread.run_sync(chunk_text, TOPIC_A + TOPIC_B, config, ctx)
    assert len(chunks) == 2
    assert chunks[0].metadata["embedding_model"] == "retrivex-hash-384"


def test_messages_helper_returns_system_and_user() -> None:
    msgs = build_contextualize_messages(title="t", section="s", lead="l", document="d", chunk="c")
    assert [m.role for m in msgs] == ["system", "user"]
    assert isinstance(msgs[0], Message)


def test_unavailable_error_is_still_raised_for_missing_base() -> None:
    from dataclasses import replace

    from retrivex.chunking import get_spec, registry

    registry._SPECS["code_aware"] = replace(get_spec("code_aware"), fn=None)
    try:
        with pytest.raises(ChunkingMethodUnavailable):
            chunk_text(DOC, cfg("contextual", base_method="code_aware"))
    finally:
        registry._SPECS["code_aware"] = replace(
            get_spec("code_aware"), fn=registry.chunk_code_aware
        )
