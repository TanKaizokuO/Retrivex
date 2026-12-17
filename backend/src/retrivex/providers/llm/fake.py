"""Deterministic offline LLM. Every result has `provider="fake"` so output is always labelled.

Handlers are keyed by `LLMTask`. P04 implements `generic` (echo of the first user line) and
`answer` (extractive: the two context sentences with the most query-word overlap). Later phases
register more with `@fake_handler(LLMTask.X)`.

Answer prompt convention (see `build_answer_prompt`): the last user message holds a `Context:`
section and a `Question:` section.
"""

import math
import re
from collections.abc import Callable
from typing import Any

from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import (
    BaseLLM,
    LLMTask,
    Message,
    RawCompletion,
    Usage,
)
from retrivex.providers.llm.prompts import deterministic_context, parse_contextualize_hints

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


@fake_handler(LLMTask.ANSWER)
def _answer(messages: list[Message]) -> str:
    users = [m.content for m in messages if m.role == "user"]
    question, context = parse_answer_prompt(users[-1] if users else "")
    return extractive_answer(question, context)


CONTEXT_MAX_CHARS = 400  # about 100 tokens


@fake_handler(LLMTask.CONTEXTUALIZE_CHUNK)
def _contextualize_chunk(messages: list[Message]) -> str:
    """Deterministic context from the prompt hints (title, section path, section lead)."""
    users = [m.content for m in messages if m.role == "user"]
    hints = parse_contextualize_hints(users[-1] if users else "")
    return deterministic_context(
        hints.get("title", ""), hints.get("section", ""), hints.get("lead", ""), CONTEXT_MAX_CHARS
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
