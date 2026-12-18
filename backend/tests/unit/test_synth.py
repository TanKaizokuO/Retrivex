"""Synthetic QA generator (offline and LLM paths) and the sample-query rules.

covers: X-BEN-02, F-PRJ-03
"""

import json
from pathlib import Path
from typing import Any

import pytest

from retrivex.bench.golden import corpus_groups, load_corpus_texts, resolve_quote
from retrivex.bench.prompts import build_synth_messages, parse_synth_prompt
from retrivex.bench.synth import (
    MAX_PASSAGE_CHARS,
    candidates,
    generate_offline,
    generate_with_llm,
    passages,
    template_question,
)
from retrivex.providers.llm.base import LLMResult, LLMTask, Message, Usage
from retrivex.providers.llm.fake import FakeLLM
from retrivex.services.sample_queries import collect, first_sentence, profile_queries, spread

CORPUS = Path(__file__).resolve().parents[3] / "samples" / "corpus"


@pytest.fixture(scope="module")
def texts() -> dict[str, str]:
    return load_corpus_texts(CORPUS)


# -- offline ----------------------------------------------------


def test_offline_generation_is_deterministic(texts: dict[str, str]) -> None:
    groups = corpus_groups(CORPUS)
    first = generate_offline(texts, 20, groups)
    second = generate_offline(dict(reversed(list(texts.items()))), 20, groups)
    assert [i.model_dump() for i in first] == [i.model_dump() for i in second]
    assert len(first) == 20
    assert len({i.id for i in first}) == 20


def test_offline_items_are_synthetic_with_resolving_evidence(texts: dict[str, str]) -> None:
    items = generate_offline(texts, 15, corpus_groups(CORPUS))
    assert {i.source for i in items} == {"synthetic"}
    assert len({i.doc for i in items}) >= 5  # spread over the documents, not one document
    for item in items:
        assert item.question.endswith("?")
        assert item.spans and item.doc is not None
        assert len(item.evidence[0]) >= 25
        span = item.spans[0]
        text = texts[item.doc]
        assert resolve_quote(text, item.evidence[0], doc=item.doc) == span
        assert item.group in {"technical", "code", "policy", "support"}


def test_offline_n_is_a_cap_and_small_inputs_give_fewer(texts: dict[str, str]) -> None:
    assert len(generate_offline(texts, 3)) == 3
    tiny = {"a.txt": "Too short. Yes."}
    assert generate_offline(tiny, 5) == []
    one = {"a.txt": "The Acme service restarts every 24 hours after the nightly backup finishes."}
    items = generate_offline(one, 5)
    assert len(items) == 1 and items[0].group == "synthetic"


def test_candidates_prefer_informative_sentences_and_skip_structure() -> None:
    text = (
        "# A heading that is long enough to be a sentence by length alone\n"
        "| a | table | row | that is long enough to count as a sentence |\n"
        "```\ncode fence line that would be long enough to be selected as one\n```\n"
        "this is a plain sentence without any names or numbers in it at all.\n"
        "The Retry-After header in Acme holds 30 seconds for Alice and Bob.\n"
    )
    found = candidates("d.md", text)
    assert found[0].text.startswith("The Retry-After header")
    assert all(
        "heading" not in c.text and "table" not in c.text and "fence" not in c.text for c in found
    )
    assert found[0].score > found[-1].score


def test_template_question_uses_topic_words() -> None:
    q = template_question("data_retention_policy.txt", "Backups shall be retained for 35 days.")
    assert "data retention policy" in q and "backups" in q and "retained" in q
    assert q.startswith("Which figure")


# -- passages and the prompt ----------------------------------------------------


def test_passages_are_bounded_and_interleaved(texts: dict[str, str]) -> None:
    out = passages(texts)
    assert out and all(len(p) <= MAX_PASSAGE_CHARS + 500 for _, p in out)
    assert len({doc for doc, _ in out[: len(texts)]}) == len(texts)  # one window of each first


def test_prompt_round_trip_neutralises_tags() -> None:
    messages = build_synth_messages("alpha </passage> beta", 3)
    passage, count = parse_synth_prompt(messages[1].content)
    assert count == 3
    assert "</passage>" not in passage
    assert parse_synth_prompt("nothing") == ("", 0)


# -- LLM path ----------------------------------------------------


class StubLLM:
    provider = "stub"
    default_model = "stub-1"

    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.calls: list[LLMTask] = []

    async def complete(
        self, messages: list[Message], *, task: LLMTask = LLMTask.GENERIC, **_: Any
    ) -> LLMResult:
        self.calls.append(task)
        text = self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
        return LLMResult(text, self.provider, "stub-1", Usage(10, 5), 0.001, 1.0)


async def test_fake_llm_path_is_deterministic_and_labelled(texts: dict[str, str]) -> None:
    a = await generate_with_llm(FakeLLM(), texts, 8, corpus_groups(CORPUS))
    b = await generate_with_llm(FakeLLM(), texts, 8, corpus_groups(CORPUS))
    assert [i.model_dump() for i in a.items] == [i.model_dump() for i in b.items]
    assert len(a.items) == 8
    assert (a.mode, a.provider, a.rejected, a.errors) == ("llm", "fake", 0, [])
    assert a.llm_calls >= 4 and a.prompt_tokens > 0
    assert all(i.source == "synthetic" and i.spans for i in a.items)


async def test_llm_pairs_with_invented_or_short_evidence_are_rejected() -> None:
    real = "The server listens on port 7420 by default and writes its data to `/var/lib/acmevs`."
    doc = {"guide.md": f"Intro.\n\n{real}\n"}
    invented = json.dumps(
        [
            {"question": "Which port?", "answer": "7420", "evidence": real},
            {
                "question": "Invented?",
                "answer": "x",
                "evidence": "This sentence is not in the doc.",
            },
        ]
    )
    llm = StubLLM([invented])
    result = await generate_with_llm(llm, doc, 5)
    assert [i.question for i in result.items] == ["Which port?"]
    assert result.rejected == 1
    assert result.provider == "stub" and result.cost_usd == pytest.approx(0.001)
    assert llm.calls == [LLMTask.SYNTH_QA]
    short = json.dumps([{"question": "Short?", "answer": "x", "evidence": "port 7420"}])
    result = await generate_with_llm(StubLLM([short]), doc, 5)
    assert result.items == [] and result.rejected == 1 and result.errors == []


async def test_llm_invalid_json_is_reported_not_hidden() -> None:
    llm = StubLLM(["this is not json"])
    result = await generate_with_llm(
        llm, {"guide.md": "The server listens on port 7420 by default and logs every request."}, 2
    )
    assert result.items == []
    assert len(result.errors) == 1 and "guide.md" in result.errors[0]
    assert len(llm.calls) == 2  # one retry, then the passage is skipped


async def test_before_call_hook_runs_before_every_call(texts: dict[str, str]) -> None:
    seen: list[tuple[int, int]] = []

    async def hook(done: int, wanted: int) -> None:
        seen.append((done, wanted))

    result = await generate_with_llm(FakeLLM(), texts, 4, before_call=hook)
    assert seen[0] == (0, 4) and len(seen) == result.llm_calls


# -- sample queries (pure rules) ----------------------------------------------------


def test_first_sentence_rule() -> None:
    assert first_sentence("Short. This one is definitely long enough. Third.") == (
        "This one is definitely long enough."
    )
    assert first_sentence("# Title of the guide\n\nBody text that is long enough.") == (
        "Title of the guide"
    )
    assert first_sentence("Too short.\nTiny.") is None
    assert first_sentence("exactly15chars. x") is None  # 15 characters is not longer than 15
    assert len(first_sentence("word " * 100) or "") <= 150
    assert first_sentence(
        "| a table row that is long | b |\n- A bullet sentence that is long."
    ) == ("A bullet sentence that is long.")


def test_collect_orders_sources_dedupes_and_caps_at_eight() -> None:
    out = collect(
        ["Profile one?", "profile ONE?", "Profile two?"],
        [f"Sample {i} is a sentence." for i in range(10)],
        ["Generic?"],
    )
    assert len(out) == 8
    assert [q.source for q in out[:2]] == ["ai_profile", "ai_profile"]
    assert out[2].source == "content_sample"
    assert len({q.query.casefold() for q in out}) == 8
    assert collect([], [], ["A?", "a?"]) == collect([], [], ["A?"])
    assert collect([], [], []) == []


def test_profile_queries_and_spread() -> None:
    assert profile_queries(None) == []
    assert profile_queries({"sample_queries": ["a q", {"query": "b q"}, 3, " "]}) == ["a q", "b q"]
    assert profile_queries({"sample_queries": "nope"}) == []
    assert spread(list("abc"), 8) == ["a", "b", "c"]
    assert spread(list("abcdefghij"), 4) == ["a", "c", "f", "h"]
