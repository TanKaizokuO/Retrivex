"""Prompt builders written by us. Every prompt text lives in `PROMPTS` and is kept verbatim in
`docs/prompts.md` (D14); a unit test fails when the two drift apart.

The contextual-chunk hint block comes first, and the query comes last in the query prompts, so
that the offline `fake` model can read them without parsing the document body.
"""

import re

from retrivex.bench.prompts import BENCH_PROMPTS
from retrivex.chunking.context_text import deterministic_context, one_line
from retrivex.evaluation.prompts import EVALUATION_PROMPTS
from retrivex.generation.prompts import GENERATION_PROMPTS
from retrivex.providers.llm.base import Message
from retrivex.recommend.prompts import RECOMMEND_PROMPTS

CONTEXTUALIZE_SYSTEM = (
    "You write a short context that situates a chunk of a document, so that the chunk can be "
    "found by search. Reply with one or two sentences of at most 100 tokens and nothing else."
)
CONTEXTUALIZE_INSTRUCTION = (
    "Give a short succinct context to situate this chunk within the overall document for the "
    "purposes of improving search retrieval of the chunk. Answer only with the succinct context "
    "and nothing else."
)
_DOC_TAG = "\n\n<document>\n"
CONTEXTUALIZE_USER_TEMPLATE = (
    "{hints}\n\n<document>\n{document}\n</document>\n"
    "Here is the chunk we want to situate within the whole document:\n"
    "<chunk>\n{chunk}\n</chunk>\n{instruction}"
)
HINT_FIELDS = ("Title", "Section", "Lead")


def build_contextualize_messages(
    *, title: str, section: str, lead: str, document: str, chunk: str
) -> list[Message]:
    hints = "\n".join(
        f"{name}: {one_line(value)}"
        for name, value in zip(HINT_FIELDS, (title, section, lead), strict=True)
    )
    user = CONTEXTUALIZE_USER_TEMPLATE.format(
        hints=hints, document=document, chunk=chunk, instruction=CONTEXTUALIZE_INSTRUCTION
    )
    return [Message("system", CONTEXTUALIZE_SYSTEM), Message("user", user)]


def parse_contextualize_hints(user_message: str) -> dict[str, str]:
    """The Title / Section / Lead hints of a prompt from `build_contextualize_messages`."""
    head = user_message.split(_DOC_TAG, 1)[0]
    hints: dict[str, str] = {}
    for line in head.splitlines():
        name, sep, value = line.partition(": ")
        if sep and name in HINT_FIELDS:
            hints[name.lower()] = value.strip()
    return hints


QUERY_MARKER = "Query: "

MULTI_QUERY_SYSTEM = (
    "You rewrite a search query. Reply with only a JSON array of strings, each a different way to "
    "ask for the same information, using different words. No explanation."
)
HYDE_SYSTEM = (
    "You write a short passage (two or three sentences) that plausibly answers the question, in "
    "the style of a reference document. Reply with the passage only."
)
EXPANSION_SYSTEM = (
    "You expand a search query. Reply with one line: the original query followed by up to eight "
    "related keywords or synonyms, separated by spaces. No explanation."
)


MULTI_QUERY_LEAD = "Write {alternatives} alternative phrasings of the query."
HYDE_LEAD = "Write the passage for this question."
EXPANSION_LEAD = "Expand this query."
QUERY_USER_TEMPLATE = "{lead}\nQuery: {query}"


def _query_message(system: str, lead: str, query: str) -> list[Message]:
    # The query comes last so that everything after the marker is the query, even when it spans
    # several lines; the offline model relies on that.
    return [
        Message("system", system),
        Message("user", QUERY_USER_TEMPLATE.format(lead=lead, query=query)),
    ]


def build_multi_query_messages(query: str, alternatives: int) -> list[Message]:
    return _query_message(
        MULTI_QUERY_SYSTEM, MULTI_QUERY_LEAD.format(alternatives=alternatives), query
    )


def build_hyde_messages(query: str) -> list[Message]:
    return _query_message(HYDE_SYSTEM, HYDE_LEAD, query)


def build_expansion_messages(query: str) -> list[Message]:
    return _query_message(EXPANSION_SYSTEM, EXPANSION_LEAD, query)


def parse_query_prompt(user_message: str) -> tuple[str, int]:
    """(query, number of alternatives asked for, 0 when not stated) of a prompt built above."""
    head, _, query = user_message.partition(QUERY_MARKER)
    count = 0
    for word in head.split():
        if word.isdigit():
            count = int(word)
            break
    return query.strip(), count


# --- rerankers (F-RRK-07, F-RRK-08) -------------------------------------------------------------

POINTWISE_MAX_CHARS = 2000  # document text sent to the pointwise reranker
LISTWISE_MAX_CHARS = 1500  # per passage sent to the listwise reranker
RERANK_POINTWISE_SYSTEM = (
    "You judge how relevant a document is to a query. Reply with a single number from 0 (not "
    "relevant) to 10 (fully answers the query) and nothing else."
)
RERANK_POINTWISE_USER_TEMPLATE = "Query: {query}\n\nDocument:\n{document}"
RERANK_LISTWISE_SYSTEM = (
    "You rank passages by relevance to a query. Reply with only a JSON array of the passage "
    "numbers, most relevant first, each number exactly once. No explanation."
)
RERANK_LISTWISE_USER_TEMPLATE = (
    "Query: {query}\n\nPassages:\n{passages}\n\nRank the {count} passages above by relevance "
    "to the query."
)
RERANK_LISTWISE_PASSAGE_TEMPLATE = "[{number}] {passage}"
_POINTWISE_DOC_TAG = "\n\nDocument:\n"
_LISTWISE_PASSAGES_TAG = "\n\nPassages:\n"
_LISTWISE_RANK_TAG = "\n\nRank the "
_PASSAGE_LINE_RE = re.compile(r"^\[(\d+)\] ?(.*)$")


def build_pointwise_messages(query: str, document: str) -> list[Message]:
    user = RERANK_POINTWISE_USER_TEMPLATE.format(
        query=query, document=document[:POINTWISE_MAX_CHARS]
    )
    return [Message("system", RERANK_POINTWISE_SYSTEM), Message("user", user)]


def parse_pointwise_prompt(user_message: str) -> tuple[str, str]:
    """(query, document) of a prompt from `build_pointwise_messages`."""
    head, _, document = user_message.partition(_POINTWISE_DOC_TAG)
    return head.removeprefix(QUERY_MARKER).strip(), document.strip()


def build_listwise_messages(query: str, passages: list[str]) -> list[Message]:
    """Passages are numbered from 1 and each is collapsed to one line, so a line is a passage."""
    lines = "\n".join(
        RERANK_LISTWISE_PASSAGE_TEMPLATE.format(
            number=i, passage=one_line(passage)[:LISTWISE_MAX_CHARS]
        )
        for i, passage in enumerate(passages, start=1)
    )
    user = RERANK_LISTWISE_USER_TEMPLATE.format(query=query, passages=lines, count=len(passages))
    return [Message("system", RERANK_LISTWISE_SYSTEM), Message("user", user)]


def parse_listwise_prompt(user_message: str) -> tuple[str, list[str]]:
    """(query, passages in prompt order) of a prompt from `build_listwise_messages`."""
    head, _, rest = user_message.partition(_LISTWISE_PASSAGES_TAG)
    body = rest.split(_LISTWISE_RANK_TAG, 1)[0]
    passages: list[str] = []
    for line in body.splitlines():
        match = _PASSAGE_LINE_RE.match(line)
        if match:
            passages.append(match.group(2))
    return head.removeprefix(QUERY_MARKER).strip(), passages


# Every prompt text by key, verbatim in docs/prompts.md (D14). Keys are `<prompt>.<part>`.
PROMPTS: dict[str, str] = {
    "contextualize_chunk.system": CONTEXTUALIZE_SYSTEM,
    "contextualize_chunk.instruction": CONTEXTUALIZE_INSTRUCTION,
    "contextualize_chunk.user_template": CONTEXTUALIZE_USER_TEMPLATE,
    "multi_query.system": MULTI_QUERY_SYSTEM,
    "multi_query.lead": MULTI_QUERY_LEAD,
    "hyde.system": HYDE_SYSTEM,
    "hyde.lead": HYDE_LEAD,
    "query_expansion.system": EXPANSION_SYSTEM,
    "query_expansion.lead": EXPANSION_LEAD,
    "query.user_template": QUERY_USER_TEMPLATE,
    "rerank_pointwise.system": RERANK_POINTWISE_SYSTEM,
    "rerank_pointwise.user_template": RERANK_POINTWISE_USER_TEMPLATE,
    "rerank_listwise.system": RERANK_LISTWISE_SYSTEM,
    "rerank_listwise.user_template": RERANK_LISTWISE_USER_TEMPLATE,
    "rerank_listwise.passage_template": RERANK_LISTWISE_PASSAGE_TEMPLATE,
    **GENERATION_PROMPTS,
    **EVALUATION_PROMPTS,
    **BENCH_PROMPTS,
    **RECOMMEND_PROMPTS,
}


__all__ = [
    "CONTEXTUALIZE_INSTRUCTION",
    "CONTEXTUALIZE_SYSTEM",
    "PROMPTS",
    "build_contextualize_messages",
    "build_expansion_messages",
    "build_hyde_messages",
    "build_listwise_messages",
    "build_multi_query_messages",
    "build_pointwise_messages",
    "deterministic_context",
    "parse_contextualize_hints",
    "parse_listwise_prompt",
    "parse_pointwise_prompt",
    "parse_query_prompt",
]
