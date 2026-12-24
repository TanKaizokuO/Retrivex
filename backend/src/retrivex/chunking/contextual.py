"""Contextual chunking (F-CHK-11, decision D21).

Wraps a base strategy (``config.base_method``, default recursive). ``Chunk.text`` stays the exact
source slice. Each chunk gains ``metadata.context`` (at most 100 tokens, about 400 characters) and
``metadata.embed_text = context + "\\n\\n" + text`` for embedding and keyword indexing.

- With an LLM callable in the context, the context is generated per chunk from the document
  (truncated to ``context.max_doc_chars`` around the chunk), cached (see below), and the cost is
  accumulated in ``context.stats``. A per-chunk provider failure is reported (``context_error``)
  and that chunk gets the deterministic context.
- With no LLM, or with the offline ``fake`` one, the context is deterministic:
  ``Document: <title>. Section: <heading path>. <first sentence of the section>``,
  ``metadata.context_source = "deterministic"``. Real model output has ``"llm"``.

The section path and lead sentence are those of the position where the chunk starts *without its
overlap*: the characters it repeats from the chunk before may belong to the previous section, and
must not decide the label. A context is cached per (document sha, chunk span, model, title,
section, lead): identical files with different names do not share one.

Other metadata: ``base_method``, ``context_provider`` (None when no model was called) and, on a
failure, ``context_error``. ``context.stats`` ends with ``llm_calls``, ``cache_hits``, ``failures``,
``deterministic``, ``cost_usd`` (None when some model has no price), token counts, ``provider``,
``model``.
"""

import hashlib
from bisect import bisect_right
from dataclasses import replace
from typing import Any

from retrivex.chunking.base import (
    Chunk,
    ChunkConfig,
    ChunkingContext,
    ChunkingError,
    ChunkingMethodUnavailable,
    ContextOutcome,
    ContextRequest,
)
from retrivex.chunking.context_text import deterministic_context
from retrivex.chunking.headings import Heading, find_headings, heading_paths
from retrivex.chunking.text_utils import sentence_spans

CONTEXT_MAX_TOKENS = 100
CONTEXT_MAX_CHARS = 400  # 4 characters per token, the same estimate the fake LLM uses
LEAD_MAX_CHARS = 160
FAKE_PROVIDER = "fake"


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _excerpt(text: str, start: int, end: int, max_chars: int) -> tuple[str, bool]:
    """The document, or a ``max_chars`` window around the chunk when it is longer."""
    if len(text) <= max_chars:
        return text, False
    lo = max(0, min((start + end) // 2 - max_chars // 2, len(text) - max_chars))
    return text[lo : lo + max_chars], True


class _Sections:
    """Heading path and first sentence of the section that contains a position."""

    def __init__(self, text: str, metadata: dict[str, Any]) -> None:
        self._text = text
        self._headings: list[Heading] = find_headings(
            text, metadata.get("headings"), metadata.get("file_type")
        )
        self._paths = heading_paths(self._headings)
        self._starts = [h.start for h in self._headings]
        self._leads: dict[int, str] = {}

    def at(self, pos: int) -> tuple[str, str]:
        idx = bisect_right(self._starts, pos) - 1
        section = " > ".join(self._paths[idx]) if idx >= 0 else ""
        if idx not in self._leads:
            lo = self._headings[idx].end if idx >= 0 else 0
            hi = self._starts[idx + 1] if idx + 1 < len(self._starts) else len(self._text)
            first = sentence_spans(self._text[lo:hi])
            self._leads[idx] = (
                _clip(self._text[lo + first[0][0] : lo + first[0][1]], LEAD_MAX_CHARS)
                if first
                else ""
            )
        return section, self._leads[idx]


def _own_start(text: str, start: int, end: int, previous_end: int) -> int:
    """Where the chunk ``[start, end)`` starts without its overlap: the first non-blank character
    past the chunk before it (``start`` when the chunk has nothing of its own)."""
    pos = max(start, previous_end)
    while pos < end and text[pos].isspace():
        pos += 1
    return pos if pos < end else start


def _new_stats() -> dict[str, Any]:
    return {
        "llm_calls": 0,
        "cache_hits": 0,
        "failures": 0,
        "deterministic": 0,
        "cost_usd": 0.0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "provider": None,
        "model": None,
    }


def _add_cost(stats: dict[str, Any], outcome: ContextOutcome) -> None:
    if outcome.cost_usd is None or stats["cost_usd"] is None:
        stats["cost_usd"] = None  # a model without a price: the total is unknown, never guessed
    else:
        stats["cost_usd"] += outcome.cost_usd
    stats["prompt_tokens"] += outcome.prompt_tokens
    stats["completion_tokens"] += outcome.completion_tokens
    stats["provider"], stats["model"] = outcome.provider, outcome.model


def chunk_contextual(
    text: str, config: ChunkConfig, context: ChunkingContext | None = None
) -> list[Chunk]:
    from retrivex.chunking.registry import get_spec  # registry imports this module
    from retrivex.providers.errors import ProviderError  # errors.py imports chunking

    base = config.base_method
    if base == "contextual":
        raise ChunkingError("base_method cannot be 'contextual'")
    spec = get_spec(base)
    if spec.fn is None:
        raise ChunkingMethodUnavailable(base, "not implemented yet (base of contextual)")
    ctx = context if context is not None else ChunkingContext()
    base_chunks = spec.fn(text, config.model_copy(update={"method": base}), ctx)

    sections = _Sections(text, ctx.metadata)
    title = ctx.title or "Untitled"
    sha = ctx.doc_sha or hashlib.sha256(text.encode("utf-8")).hexdigest()
    stats = _new_stats()
    ctx.stats["contextual"] = stats
    out: list[Chunk] = []
    previous_end = 0
    for chunk in base_chunks:
        if ctx.check_cancel is not None:
            ctx.check_cancel()
        section, lead = sections.at(
            _own_start(text, chunk.start_char, chunk.end_char, previous_end)
        )
        previous_end = chunk.end_char
        fallback = deterministic_context(title, section, lead, CONTEXT_MAX_CHARS)
        generated, provider, error = fallback, None, None
        if ctx.llm is not None:
            span = (chunk.start_char, chunk.end_char)
            key = (sha, *span, ctx.llm_model or "", title, section, lead)
            outcome = ctx.cache.get(key)
            if outcome is not None:
                stats["cache_hits"] += 1
            else:
                document, truncated = _excerpt(
                    text, chunk.start_char, chunk.end_char, ctx.max_doc_chars
                )
                request = ContextRequest(
                    document, chunk.text, title, section, lead, doc_truncated=truncated
                )
                try:
                    outcome = ctx.llm(request)
                except ProviderError as exc:
                    stats["failures"] += 1
                    error = exc.reason
                else:
                    stats["llm_calls"] += 1
                    ctx.cache[key] = outcome
                    _add_cost(stats, outcome)
            if outcome is not None and outcome.text.strip():
                generated, provider = _clip(outcome.text, CONTEXT_MAX_CHARS), outcome.provider
            elif outcome is not None:
                error = "empty_context"
        source = "llm" if provider not in (None, FAKE_PROVIDER) else "deterministic"
        if source == "deterministic":
            stats["deterministic"] += 1
        meta = {
            **chunk.metadata,
            "base_method": base,
            "context": generated,
            "embed_text": f"{generated}\n\n{chunk.text}",
            "context_source": source,
            "context_provider": provider,
        }
        if error is not None:
            meta["context_error"] = error
        out.append(replace(chunk, metadata=meta))
    return out
