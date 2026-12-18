"""docs/prompts.md keeps every prompt verbatim (D14): the file and `PROMPTS` cannot drift apart."""

import re
from pathlib import Path

from retrivex.providers.llm import prompts
from retrivex.providers.llm.prompts import PROMPTS

DOC = Path(__file__).resolve().parents[3] / "docs" / "prompts.md"
_BLOCK = re.compile(r"```text\n(.*?)\n```", re.DOTALL)


def _documented() -> dict[str, str]:
    """Section key -> the text block under its `## key` heading."""
    out: dict[str, str] = {}
    for section in DOC.read_text(encoding="utf-8").split("\n## ")[1:]:
        key, _, body = section.partition("\n")
        match = _BLOCK.search(body)
        assert match is not None, key
        out[key.strip()] = match.group(1)
    return out


def test_every_prompt_is_in_the_doc_verbatim() -> None:
    documented = _documented()
    assert set(documented) == set(PROMPTS)
    for key, value in PROMPTS.items():
        assert documented[key] == value, key


def test_doc_has_the_augmentation_and_contextual_prompts() -> None:
    keys = set(_documented())
    for required in (
        "multi_query.system",
        "hyde.system",
        "query_expansion.system",
        "contextualize_chunk.system",
        "contextualize_chunk.instruction",
    ):
        assert required in keys


def test_builders_use_the_documented_templates() -> None:
    multi = prompts.build_multi_query_messages("why is the sky blue", 2)
    assert multi[0].content == PROMPTS["multi_query.system"]
    assert multi[1].content == PROMPTS["query.user_template"].format(
        lead=PROMPTS["multi_query.lead"].format(alternatives=2), query="why is the sky blue"
    )
    assert prompts.build_hyde_messages("q")[1].content == PROMPTS["query.user_template"].format(
        lead=PROMPTS["hyde.lead"], query="q"
    )
    assert prompts.build_expansion_messages("q")[0].content == PROMPTS["query_expansion.system"]
    ctx = prompts.build_contextualize_messages(
        title="T", section="S", lead="L", document="DOC", chunk="CH"
    )
    assert ctx[0].content == PROMPTS["contextualize_chunk.system"]
    assert ctx[1].content == PROMPTS["contextualize_chunk.user_template"].format(
        hints="Title: T\nSection: S\nLead: L",
        document="DOC",
        chunk="CH",
        instruction=PROMPTS["contextualize_chunk.instruction"],
    )
    point = prompts.build_pointwise_messages("q", "d")
    assert point[0].content == PROMPTS["rerank_pointwise.system"]
    assert point[1].content == PROMPTS["rerank_pointwise.user_template"].format(
        query="q", document="d"
    )
    lst = prompts.build_listwise_messages("q", ["a", "b"])
    assert lst[0].content == PROMPTS["rerank_listwise.system"]
    assert lst[1].content == PROMPTS["rerank_listwise.user_template"].format(
        query="q",
        passages="\n".join(
            PROMPTS["rerank_listwise.passage_template"].format(number=n, passage=p)
            for n, p in ((1, "a"), (2, "b"))
        ),
        count=2,
    )


def test_prompt_parsers_round_trip() -> None:
    q, d = prompts.parse_pointwise_prompt(
        prompts.build_pointwise_messages("what is rrf", "multi\nline doc")[1].content
    )
    assert (q, d) == ("what is rrf", "multi\nline doc")
    q2, passages = prompts.parse_listwise_prompt(
        prompts.build_listwise_messages("find me", ["one\ntwo", "three"])[1].content
    )
    assert (q2, passages) == ("find me", ["one two", "three"])
