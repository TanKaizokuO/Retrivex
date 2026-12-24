"""LLM rerankers: pointwise 0-10 grades and listwise sliding windows (F-RRK-07, F-RRK-08).

Failures are explicit. A document the model could not grade is `unscored` (never 0.0) and the result
is `partial`; if nothing could be graded the rerank fails with `RerankerFailed`. A missing LLM
configuration (`ProviderUnavailable`) is not swallowed. Errors name the provider reason only: never
the prompt, the query or the document text.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Sequence

from retrivex.providers.errors import ProviderError, ProviderUnavailable
from retrivex.providers.llm.base import LLM, LLMResult, LLMTask, parse_json_reply
from retrivex.providers.llm.prompts import build_listwise_messages, build_pointwise_messages
from retrivex.providers.metering import is_paid
from retrivex.rerank.base import (
    RerankerFailed,
    RerankResult,
    RerankUsage,
    check_top_k,
    finish,
    sort_by_score,
)
from retrivex.retrieval.base import RetrievedChunk

DEFAULT_CONCURRENCY = 5
POINTWISE_MAX_TOKENS = 8
LISTWISE_MAX_TOKENS = 200
DEFAULT_WINDOW = 10
DEFAULT_STEP = 5
MAX_SCORE = 10.0

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")
_RANGE_RE = re.compile(r"\d\s*(?:-|to)\s*\d")
_INT_RE = re.compile(r"\d+")
# A stated ranking: numbers joined by `>` (`=` for a tie), each optionally bracketed.
_CHAIN_RE = re.compile(r"\[?\s*\d+\s*\]?(?:\s*[>=]\s*\[?\s*\d+\s*\]?)+")
# Numbers joined by `,` or `>`, each optionally bracketed: `[3, 1, 2]`, `3 > 1`, `[3] > [1]`.
_ORDER_RE = re.compile(r"\[?\s*\d+\s*\]?(?:\s*[,>]\s*\[?\s*\d+\s*\]?)+")
_BRACKETED_RE = re.compile(r"\[\s*(\d+)\s*\]")


def parse_grade(reply: str) -> float | None:
    """The first number of the reply clamped to [0, 10]; None when there is none. A reply that is a
    range ("0-10") echoes the scale instead of grading, so it is unparseable (not 0)."""
    if _RANGE_RE.search(reply):
        return None
    match = _NUMBER_RE.search(reply)
    if match is None:
        return None
    return min(max(float(match.group()), 0.0), MAX_SCORE)


def _usage_of(usage: RerankUsage, result: LLMResult) -> None:
    usage.add(result.usage.prompt_tokens, result.usage.completion_tokens, result.cost_usd)


class LLMPointwiseReranker:
    """One LLM call per document, at most `concurrency` at a time."""

    name = "llm_pointwise"

    def __init__(
        self, llm: LLM, *, model: str | None = None, concurrency: int = DEFAULT_CONCURRENCY
    ) -> None:
        self._llm = llm
        self._model = model
        self._concurrency = max(1, concurrency)

    def model_calls(self, candidates: int) -> int:
        return candidates if is_paid(self._llm.provider) else 0

    async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> RerankResult:
        check_top_k(top_k)
        usage = RerankUsage()
        grades: dict[uuid.UUID, float] = {}
        failures: dict[str, int] = {}
        models: set[str] = set()
        semaphore = asyncio.Semaphore(self._concurrency)

        async def grade(item: RetrievedChunk) -> None:
            async with semaphore:
                try:
                    result = await self._llm.complete(
                        build_pointwise_messages(query, item.ranking_text),
                        task=LLMTask.RERANK_POINTWISE,
                        model=self._model,
                        temperature=0.0,
                        max_tokens=POINTWISE_MAX_TOKENS,
                    )
                except ProviderUnavailable:
                    raise
                except ProviderError as exc:
                    failures[exc.reason] = failures.get(exc.reason, 0) + 1
                    return
            _usage_of(usage, result)
            models.add(result.model)
            value = parse_grade(result.text)
            if value is None:
                failures["unparseable_reply"] = failures.get("unparseable_reply", 0) + 1
            else:
                grades[item.chunk_id] = value

        await asyncio.gather(*(grade(it) for it in items))
        provider = self._llm.provider
        model = next(iter(models)) if len(models) == 1 else self._model
        if items and not grades:
            raise RerankerFailed(
                "The language model could not grade any document",
                cause=_summary(failures),
                provider=provider,
            )
        unscored = frozenset(it.chunk_id for it in items if it.chunk_id not in grades)
        error = (
            f"{len(unscored)} of {len(items)} documents could not be graded ({_summary(failures)})"
            if unscored
            else None
        )
        return RerankResult(
            items=finish(sort_by_score(items, grades), grades, top_k),
            implementation="llm_pointwise",
            score_kind="llm_grade",
            status="partial" if unscored else "ok",
            error=error,
            provider=provider,
            model=model,
            unscored_ids=unscored,
            usage=usage,
        )


def _summary(failures: dict[str, int]) -> str:
    return ", ".join(f"{reason}: {count}" for reason, count in sorted(failures.items())) or "none"


def window_starts(count: int, size: int, step: int) -> list[int]:
    """Start positions of the windows, from the end of the list toward the front: the first window
    is the last `size` positions, each next one starts `step` earlier, down to position 0."""
    if count <= size:
        return [0]
    starts: list[int] = []
    start = count - size
    while True:
        starts.append(start)
        if start == 0:
            return starts
        start = max(0, start - step)


def _numbers_in_prose(reply: str) -> list[int]:
    """The ordering a prose reply states, so a count in it ("the 10 passages") is not read as a
    passage number: the longest `>` chain, else the longest list of joined numbers, else the
    bracketed ones, else all. A chain wins because a comma list is often the rejected passages."""
    chains = [m for m in _CHAIN_RE.findall(reply) if ">" in m]
    lists = [_INT_RE.findall(m) for m in chains or _ORDER_RE.findall(reply)]
    if lists:
        found = max(reversed(lists), key=len)  # of equally long lists, the last one
    else:
        found = _BRACKETED_RE.findall(reply) or _INT_RE.findall(reply)
    return [int(n) for n in found]


def parse_permutation(reply: str, size: int) -> list[int] | None:
    """0-based order from a reply of 1-based passage numbers: a JSON list, else the list the text
    states (`_numbers_in_prose`). Out-of-range and repeated numbers are dropped and missing ones
    keep their original order at the end. None when no valid number is found."""
    numbers: list[int] = []
    try:
        parsed = parse_json_reply(reply)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, list):
        numbers = [n for n in parsed if isinstance(n, int) and not isinstance(n, bool)]
    if not numbers:
        numbers = _numbers_in_prose(reply)
    order: list[int] = []
    for number in numbers:
        index = number - 1
        if 0 <= index < size and index not in order:
            order.append(index)
    if not order:
        return None
    return order + [i for i in range(size) if i not in order]


class LLMListwiseReranker:
    """Asks for a permutation of a window of passages; windows slide from the end to the front."""

    name = "llm_listwise"

    def __init__(
        self,
        llm: LLM,
        *,
        model: str | None = None,
        window_size: int = DEFAULT_WINDOW,
        step_size: int = DEFAULT_STEP,
    ) -> None:
        self._llm = llm
        self._model = model
        self._window = window_size
        self._step = step_size

    def model_calls(self, candidates: int) -> int:
        if not candidates or not is_paid(self._llm.provider):
            return 0
        return len(window_starts(candidates, self._window, self._step))

    async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> RerankResult:
        check_top_k(top_k)
        usage = RerankUsage()
        order = list(items)
        covered: set[uuid.UUID] = set()
        failures: dict[str, int] = {}
        models: set[str] = set()
        for start in window_starts(len(order), self._window, self._step) if order else []:
            window = order[start : start + self._window]
            try:
                result = await self._llm.complete(
                    build_listwise_messages(query, [it.ranking_text for it in window]),
                    task=LLMTask.RERANK_LISTWISE,
                    model=self._model,
                    temperature=0.0,
                    max_tokens=LISTWISE_MAX_TOKENS,
                )
            except ProviderUnavailable:
                raise
            except ProviderError as exc:
                failures[exc.reason] = failures.get(exc.reason, 0) + 1
                continue
            _usage_of(usage, result)
            models.add(result.model)
            permutation = parse_permutation(result.text, len(window))
            if permutation is None:
                failures["unparseable_reply"] = failures.get("unparseable_reply", 0) + 1
                continue
            order[start : start + self._window] = [window[i] for i in permutation]
            covered.update(it.chunk_id for it in window)
        provider = self._llm.provider
        model = next(iter(models)) if len(models) == 1 else self._model
        if items and not covered:
            raise RerankerFailed(
                "The language model could not rank any window of documents",
                cause=_summary(failures),
                provider=provider,
            )
        # 1 / (position + 1) of the final order is a position, not a model score: it is labelled
        # `positional`, and documents no successful window covered get no score at all.
        scores = {
            it.chunk_id: 1.0 / pos
            for pos, it in enumerate(order, start=1)
            if it.chunk_id in covered
        }
        unscored = frozenset(it.chunk_id for it in order if it.chunk_id not in covered)
        return RerankResult(
            items=finish(order, scores, top_k),
            implementation="llm_listwise",
            score_kind="positional",
            status="partial" if failures else "ok",
            error=(
                f"{sum(failures.values())} window(s) kept their order ({_summary(failures)})"
                if failures
                else None
            ),
            provider=provider,
            model=model,
            unscored_ids=unscored,
            usage=usage,
        )
