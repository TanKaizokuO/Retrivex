"""Deterministic offline LLM. Every result has `provider="fake"` so output is always labelled.

Handlers are keyed by `LLMTask`. P04 implements `generic` (echo of the first user line) and
`answer` (extractive: the two context sentences with the most query-word overlap). Later phases
register more with `@fake_handler(LLMTask.X)`.

Answer prompt convention (see `build_answer_prompt`): the last user message holds a `Context:`
section and a `Question:` section.
"""

import json
import math
import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from retrivex.bench.prompts import parse_synth_prompt
from retrivex.bench.synth import fake_reply
from retrivex.evaluation.prompts import parse_extract_claims_prompt, parse_verify_claim_prompt
from retrivex.generation.prompts import (
    parse_answer_prompt as parse_generation_prompt,
)
from retrivex.generation.prompts import parse_chunk_judge_prompt, parse_judge_prompt
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import (
    BaseLLM,
    LLMTask,
    Message,
    RawCompletion,
    Usage,
)
from retrivex.providers.llm.prompts import (
    deterministic_context,
    parse_contextualize_hints,
    parse_listwise_prompt,
    parse_pointwise_prompt,
    parse_query_prompt,
)
from retrivex.recommend.prompts import (
    parse_explain_prompt,
    parse_profile_prompt,
    parse_select_prompt,
)

FAKE_PROVIDER = "fake"
FAKE_MODEL = "fake"
ANSWER_SENTENCES = 2
NO_CONTEXT_ANSWER = "No context was provided, so no answer can be extracted."

FakeHandler = Callable[[list[Message]], str]
FAKE_HANDLERS: dict[LLMTask, FakeHandler] = {}

_WORD_RE = re.compile(r"[a-z0-9]+")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_STOPWORDS = frozenset(
    {
        *("a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "is", "are"),
        *("was", "were", "be", "by", "at", "as", "it", "its", "this", "that", "these", "those"),
        *("what", "which", "who", "whom", "how", "why", "when", "where", "does", "do", "did"),
        *("from", "into", "about"),
    }
)
_SECTION_RE = re.compile(r"^(Context|Question):[ \t]*", re.IGNORECASE | re.MULTILINE)


def fake_handler(task: LLMTask) -> Callable[[FakeHandler], FakeHandler]:
    """Register the fake handler for `task`."""

    def decorator(fn: FakeHandler) -> FakeHandler:
        FAKE_HANDLERS[task] = fn
        return fn

    return decorator


def build_answer_prompt(question: str, context: str) -> str:
    """The user message layout the fake `answer` handler (and later generators) rely on."""
    return f"Context:\n{context}\n\nQuestion: {question}"


def parse_answer_prompt(text: str) -> tuple[str, str]:
    """(question, context) from a user message holding `Context:` and `Question:` sections."""
    sections: dict[str, str] = {}
    matches = list(_SECTION_RE.finditer(text))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        sections.setdefault(match.group(1).lower(), text[match.end() : end].strip())
    return sections.get("question", ""), sections.get("context", "")


def _tokens(text: str) -> set[str]:
    return {t for t in _WORD_RE.findall(text.lower()) if t not in _STOPWORDS}


def extractive_answer(question: str, context: str, k: int = ANSWER_SENTENCES) -> str:
    """The `k` context sentences with the largest word overlap with `question`, in source order."""
    sentences = [s.strip() for s in _SENTENCE_RE.split(context) if s.strip()]
    if not sentences:
        return NO_CONTEXT_ANSWER
    wanted = _tokens(question)
    scored = sorted(
        ((len(wanted & _tokens(s)), -i, i) for i, s in enumerate(sentences)), reverse=True
    )
    chosen = sorted(i for _, _, i in scored[:k])
    return " ".join(sentences[i] for i in chosen)


@fake_handler(LLMTask.GENERIC)
def _generic(messages: list[Message]) -> str:
    for message in messages:
        if message.role == "user":
            first = message.content.strip().splitlines()
            return first[0] if first else "(empty)"
    return "(no user message)"


_CITATION_RE = re.compile(r"\[\d+(?:\s*,\s*\d+)*\]")


def cited_answer(passages: list[tuple[int, str]], question: str, k: int = ANSWER_SENTENCES) -> str:
    """The `k` sentences with the largest word overlap with `question`, in source order, each
    followed by the number of the passage it came from (`... [2]`)."""
    sentences = [
        (number, sentence.strip())
        for number, passage in passages
        for sentence in _SENTENCE_RE.split(passage)
        if sentence.strip()
    ]
    if not sentences:
        return NO_CONTEXT_ANSWER
    wanted = _tokens(question)
    scored = sorted(
        ((len(wanted & _tokens(text)), -i, i) for i, (_, text) in enumerate(sentences)),
        reverse=True,
    )
    chosen = sorted(i for _, _, i in scored[:k])
    return " ".join(f"{sentences[i][1]} [{sentences[i][0]}]" for i in chosen)


@fake_handler(LLMTask.ANSWER)
def _answer(messages: list[Message]) -> str:
    users = [m.content for m in messages if m.role == "user"]
    last = users[-1] if users else ""
    parsed = parse_generation_prompt(last)
    if parsed is not None:
        return cited_answer(parsed[1], parsed[0])
    question, context = parse_answer_prompt(last)
    return extractive_answer(question, context)


def _grade(fraction: float) -> int:
    """A 0-1 share as a 1-5 grade."""
    return 1 + round(4 * max(0.0, min(1.0, fraction)))


@fake_handler(LLMTask.JUDGE_ANSWER)
def _judge_answer(messages: list[Message]) -> str:
    """Overlap-based grades (offline, labelled fake): relevance is the share of question words in
    the answer, faithfulness the share of answer words found in the context, completeness the share
    of the question words the context has that the answer covers."""
    users = [m.content for m in messages if m.role == "user"]
    question, answer, passages = parse_judge_prompt(users[-1] if users else "")
    asked = _tokens(question)
    said = _tokens(_CITATION_RE.sub(" ", answer))
    known = _tokens(" ".join(text for _, text in passages))
    relevance = len(asked & said) / len(asked) if asked else 0.0
    faithfulness = len(said & known) / len(said) if said else 0.0
    available = asked & known
    completeness = len(available & said) / len(available) if available else 0.0
    scores = [_grade(relevance), _grade(faithfulness), _grade(completeness)]
    mean = sum(scores) / 3
    verdict = "good" if mean >= 4 else "acceptable" if mean >= 3 else "poor"
    reasoning = (
        f"Offline overlap grading: {len(asked & said)} of {len(asked)} question terms appear in "
        f"the answer; {len(said & known)} of {len(said)} answer terms appear in the context."
    )
    return json.dumps(
        {
            "relevance": scores[0],
            "faithfulness": scores[1],
            "completeness": scores[2],
            "verdict": verdict,
            "reasoning": reasoning,
        }
    )


@fake_handler(LLMTask.JUDGE_CHUNKS)
def _judge_chunks(messages: list[Message]) -> str:
    """Per-chunk relevance from the share of query words the chunk contains."""
    users = [m.content for m in messages if m.role == "user"]
    query, chunks = parse_chunk_judge_prompt(users[-1] if users else "")
    wanted = _tokens(query)
    graded = [
        {
            "index": index,
            "relevance": _grade(len(wanted & _tokens(text)) / len(wanted) if wanted else 0.0),
            "reasoning": f"{len(wanted & _tokens(text))} of {len(wanted)} query terms appear.",
        }
        for index, text in chunks
    ]
    overall = round(sum(int(str(g["relevance"])) for g in graded) / len(graded)) if graded else 1
    return json.dumps(
        {
            "overall_grade": overall,
            "chunks": graded,
            "feedback": "Offline overlap grading (fake model): query terms found in each chunk.",
        }
    )


CLAIM_SUPPORT_THRESHOLD = 0.5


@fake_handler(LLMTask.EXTRACT_CLAIMS)
def _extract_claims(messages: list[Message]) -> str:
    """The text split into sentences, as a JSON array (offline stand-in for claim extraction)."""
    users = [m.content for m in messages if m.role == "user"]
    text = parse_extract_claims_prompt(users[-1] if users else "")
    return json.dumps([s.strip() for s in _SENTENCE_RE.split(text) if s.strip()])


@fake_handler(LLMTask.VERIFY_CLAIM)
def _verify_claim(messages: list[Message]) -> str:
    """`yes` when at least half of the claim's content words appear in the context."""
    users = [m.content for m in messages if m.role == "user"]
    claim, passages = parse_verify_claim_prompt(users[-1] if users else "")
    wanted = _tokens(claim)
    if not wanted:
        return "no"
    share = len(wanted & _tokens(" ".join(passages))) / len(wanted)
    return "yes" if share >= CLAIM_SUPPORT_THRESHOLD else "no"


@fake_handler(LLMTask.SYNTH_QA)
def _synth_qa(messages: list[Message]) -> str:
    """The offline generator's best sentences of the passage as a JSON array of pairs."""
    users = [m.content for m in messages if m.role == "user"]
    passage, count = parse_synth_prompt(users[-1] if users else "")
    return json.dumps(fake_reply(passage, count))


CONTEXT_MAX_CHARS = 400  # about 100 tokens


@fake_handler(LLMTask.CONTEXTUALIZE_CHUNK)
def _contextualize_chunk(messages: list[Message]) -> str:
    """Deterministic context from the prompt hints (title, section path, section lead)."""
    users = [m.content for m in messages if m.role == "user"]
    hints = parse_contextualize_hints(users[-1] if users else "")
    return deterministic_context(
        hints.get("title", ""), hints.get("section", ""), hints.get("lead", ""), CONTEXT_MAX_CHARS
    )


_SYNONYMS: dict[str, tuple[str, ...]] = {
    "cost": ("price", "expense"),
    "price": ("cost", "charge"),
    "fast": ("quick", "speed"),
    "slow": ("delay", "latency"),
    "error": ("failure", "bug"),
    "fix": ("repair", "resolve"),
    "start": ("begin", "launch"),
    "make": ("create", "build"),
    "show": ("display", "present"),
    "big": ("large", "huge"),
    "small": ("tiny", "compact"),
    "buy": ("purchase", "order"),
    "help": ("assist", "support"),
    "store": ("save", "keep"),
    "cook": ("prepare", "heat"),
    "boil": ("simmer", "heat"),
    "grow": ("plant", "cultivate"),
}
MAX_EXPANSION_TERMS = 8


def _keywords(query: str) -> list[str]:
    """The query's words without stop words, in order and without repeats."""
    seen: dict[str, None] = {}
    for word in _WORD_RE.findall(query.lower()):
        if word not in _STOPWORDS:
            seen.setdefault(word)
    return list(seen)


@fake_handler(LLMTask.MULTI_QUERY)
def _multi_query(messages: list[Message]) -> str:
    """Rule-based variants of the query (keywords only, 'information about', 'explained',
    'how does ... work'), as a JSON array."""
    users = [m.content for m in messages if m.role == "user"]
    query, count = parse_query_prompt(users[-1] if users else "")
    keywords = " ".join(_keywords(query)) or query.strip()
    candidates = [
        keywords,
        f"information about {keywords}",
        f"{keywords} explained",
        f"how does {keywords} work",
        f"details on {keywords}",
    ]
    variants = [c for c in candidates if c.lower() != query.lower() and len(c) > 3]
    return json.dumps(variants[: count if count > 0 else 3])


@fake_handler(LLMTask.HYDE)
def _hyde(messages: list[Message]) -> str:
    """A passage built from the query's own keywords. It is not an answer; it is labelled fake."""
    users = [m.content for m in messages if m.role == "user"]
    query, _ = parse_query_prompt(users[-1] if users else "")
    keywords = " ".join(_keywords(query)) or query.strip() or "the topic"
    return f"{keywords.capitalize()}. This passage is about {keywords}."


@fake_handler(LLMTask.QUERY_EXPANSION)
def _query_expansion(messages: list[Message]) -> str:
    """The query plus keywords from a small synonym table (and the keywords themselves)."""
    users = [m.content for m in messages if m.role == "user"]
    query, _ = parse_query_prompt(users[-1] if users else "")
    extra: list[str] = []
    for word in _keywords(query):
        extra.extend(_SYNONYMS.get(word, ()))
    present = set(_WORD_RE.findall(query.lower()))
    terms = [t for t in dict.fromkeys(extra) if t not in present][:MAX_EXPANSION_TERMS]
    return " ".join([query.strip(), *terms]).strip()


@fake_handler(LLMTask.RERANK_POINTWISE)
def _rerank_pointwise(messages: list[Message]) -> str:
    """0-10 from the share of the query's words that the document contains (token overlap)."""
    users = [m.content for m in messages if m.role == "user"]
    query, document = parse_pointwise_prompt(users[-1] if users else "")
    wanted = _tokens(query)
    if not wanted:
        return "0"
    return str(round(10 * len(wanted & _tokens(document)) / len(wanted)))


@fake_handler(LLMTask.RERANK_LISTWISE)
def _rerank_listwise(messages: list[Message]) -> str:
    """Passage numbers (1-based) sorted by token overlap with the query, ties in prompt order."""
    users = [m.content for m in messages if m.role == "user"]
    query, passages = parse_listwise_prompt(users[-1] if users else "")
    wanted = _tokens(query)
    order = sorted(range(len(passages)), key=lambda i: (-len(wanted & _tokens(passages[i])), i))
    return json.dumps([i + 1 for i in order])


@fake_handler(LLMTask.PROFILE_CORPUS)
def _profile_corpus(messages: list[Message]) -> str:
    samples = parse_profile_prompt(messages[-1].content)
    types = sorted({doc_type for doc_type, _ in samples})
    lines = [line for _, text in samples for line in text.splitlines()]
    words = Counter(t for _, text in samples for t in _keywords(text) if len(t) > 3)
    topics = [word for word, _ in words.most_common(3)]
    return json.dumps(
        {
            "content_types": types,
            "domain": types[0] if types else "general",
            "structure_level": "sectioned" if any(x.startswith("#") for x in lines) else "flat",
            "entity_density": "medium",
            "relationship_type": "independent",
            "expected_query_types": ["factoid"],
            "language_complexity": "moderate",
            "has_code": any(x.startswith("```") for x in lines),
            "has_tables": any(x.startswith("|") for x in lines),
            "key_observations": [f"{len(samples)} samples read"],
            "reasoning": "Offline profile of the samples.",
            "sample_queries": [f"What do the documents say about {topic}?" for topic in topics],
        }
    )


@fake_handler(LLMTask.SELECT_PIPELINE)
def _select_pipeline(messages: list[Message]) -> str:
    allowed = parse_select_prompt(messages[-1].content)
    counts = {"chunking": 2, "retrieval": 3, "reranking": 2, "embedding": 1}
    reply: dict[str, Any] = {
        stage: [
            {
                "name": name,
                "is_primary": i == 0,
                "confidence": round(0.8 - 0.1 * i, 2),
                "reasoning": "Offline choice.",
                "config": {},
            }
            for i, name in enumerate(allowed.get(stage, [])[:count])
        ]
        for stage, count in counts.items()
    }
    reply["why_not"] = [
        {"name": name, "reason": "Not needed offline."}
        for stage, count in counts.items()
        for name in allowed.get(stage, [])[count : count + 2]
    ]
    return json.dumps(reply)


@fake_handler(LLMTask.EXPLAIN_RECOMMENDATION)
def _explain_recommendation(messages: list[Message]) -> str:
    rec = parse_explain_prompt(messages[-1].content)
    return (
        f"For {rec.get('doc_type', 'general')} documents the text is split with "
        f"{rec.get('chunking_method')} chunking at {rec.get('chunk_size')} characters. "
        f"Passages are found with {rec.get('retrieval_strategy')} retrieval and ordered by the "
        f"{rec.get('reranker')} reranker. "
        f"They are embedded with {rec.get('embedding_model')}."
    )


def _approx_tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


class FakeLLM(BaseLLM):
    provider = FAKE_PROVIDER
    default_model = FAKE_MODEL

    async def _complete(
        self,
        messages: list[Message],
        *,
        task: LLMTask,
        model: str,
        temperature: float,
        max_tokens: int,
        json_schema: dict[str, Any] | None,
    ) -> RawCompletion:
        handler = FAKE_HANDLERS.get(task)
        if handler is None:
            raise ProviderError(
                f"The fake LLM has no handler for task '{task}'",
                provider=FAKE_PROVIDER,
                reason="no_fake_handler",
            )
        text = handler(messages)
        usage = Usage(
            prompt_tokens=sum(_approx_tokens(m.content) for m in messages),
            completion_tokens=_approx_tokens(text),
        )
        return RawCompletion(text=text, model=model, usage=usage, cost_usd=0.0)
