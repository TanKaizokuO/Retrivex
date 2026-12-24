"""Answer generation (F-QRY-03): numbered context `[1]..[n]`, a cited answer, typed failure.

The answer cites passages as `[n]`; `citations` maps each valid number back to its chunk, and a
number outside 1..n is reported in `invalid_citations` (never mapped to a chunk). A model failure
gives `status="failed"` with the reason: the error text is never presented as an answer, so it is
never judged. Nothing here logs the question, the context or the answer.
"""

import re
import uuid
from dataclasses import dataclass, field
from typing import Literal

from retrivex.generation.prompts import ANSWER_PASSAGE_MAX_CHARS, build_answer_messages
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLM, LLMResult, LLMTask
from retrivex.retrieval.base import RetrievedChunk

DEFAULT_TEMPERATURE = 0.7
DEFAULT_MAX_TOKENS = 512
DEFAULT_CONTEXT_CHUNKS = 5
MAX_CONTEXT_CHUNKS = 20
_CITATION_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")

AnswerStatus = Literal["ok", "failed", "skipped"]


@dataclass(frozen=True)
class Citation:
    index: int  # the number in the answer, 1-based position in the context
    chunk_id: uuid.UUID
    document_id: uuid.UUID


@dataclass
class AnswerResult:
    status: AnswerStatus
    text: str
    citations: list[Citation]
    invalid_citations: list[int]
    context_count: int
    provider: str | None = None
    model: str | None = None
    error: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = 0.0
    latency_ms: float = 0.0
    notes: list[str] = field(default_factory=list)


def cited_numbers(text: str) -> list[int]:
    """Every citation number in `text` in order of first appearance (`[1]`, `[2, 3]`)."""
    seen: dict[int, None] = {}
    for match in _CITATION_RE.finditer(text):
        for part in match.group(1).split(","):
            seen.setdefault(int(part))
    return list(seen)


def resolve_citations(text: str, chunks: list[RetrievedChunk]) -> tuple[list[Citation], list[int]]:
    """(valid citations, invalid numbers) of `text` against the numbered `chunks`."""
    citations: list[Citation] = []
    invalid: list[int] = []
    for number in cited_numbers(text):
        if 1 <= number <= len(chunks):
            chunk = chunks[number - 1]
            citations.append(Citation(number, chunk.chunk_id, chunk.document_id))
        else:
            invalid.append(number)
    return citations, invalid


async def generate_answer(
    llm: LLM,
    query: str,
    chunks: list[RetrievedChunk],
    *,
    model: str | None = None,
    temperature: float = DEFAULT_TEMPERATURE,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    context_chunks: int = DEFAULT_CONTEXT_CHUNKS,
    max_chars: int = ANSWER_PASSAGE_MAX_CHARS,
    instructions: str | None = None,
) -> AnswerResult:
    """Answer `query` from the first `context_chunks` of `chunks`, each cut to `max_chars`.
    `instructions` are added to the system prompt after its rules.

    `ProviderUnavailable` (no model configured) propagates; any other provider error is a
    `failed` result.
    """
    used = chunks[:context_chunks]
    if not used:
        return AnswerResult(
            status="skipped",
            text="",
            citations=[],
            invalid_citations=[],
            context_count=0,
            error="no context: retrieval returned no chunks",
        )
    messages = build_answer_messages(
        query, [c.text for c in used], max_chars=max_chars, instructions=instructions
    )
    try:
        result: LLMResult = await llm.complete(
            messages,
            task=LLMTask.ANSWER,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
        )
    except ProviderError as exc:
        return AnswerResult(
            status="failed",
            text="",
            citations=[],
            invalid_citations=[],
            context_count=len(used),
            provider=llm.provider,
            model=model or llm.default_model,
            error=f"{exc.reason}: {exc.message}",
        )
    citations, invalid = resolve_citations(result.text, used)
    notes: list[str] = []
    if not citations:
        notes.append("the answer cites no passage")
    if invalid:
        notes.append(f"the answer cites numbers outside 1-{len(used)}: {invalid}")
    return AnswerResult(
        status="ok",
        text=result.text.strip(),
        citations=citations,
        invalid_citations=invalid,
        context_count=len(used),
        provider=result.provider,
        model=result.model,
        prompt_tokens=result.usage.prompt_tokens,
        completion_tokens=result.usage.completion_tokens,
        cost_usd=result.cost_usd,
        latency_ms=result.latency_ms,
        notes=notes,
    )
