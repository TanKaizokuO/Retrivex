"""Query augmentation: multi-query, HyDE and query expansion (F-QRY-05, F-QRY-06, F-QRY-07).

Each augmentation returns `AugmentationResult(status ok|failed, queries, error, source llm|fake)`.
On failure the original query is used and the failure is **reported**; the prompt text is never
used as a query (spec bug fix). LLM replies are cached in a TTL cache keyed by (task, provider,
model, params, query), so a different model or variant count never shares an entry.

`run_augmented` retrieves with the augmented queries over any base strategy:

* multi_query: the original plus up to `variants - 1` rewrites; each is embedded (one batch) and
  retrieved one after the other (they share one session); results are fused with RRF (k = 60).
* hyde: the hypothetical answer is embedded and drives the vector leg; the keyword leg keeps the
  original query, so that the many terms of a generated passage do not outweigh the user's own.
* expansion: the expanded query (original plus related keywords) is embedded and used for both legs.

An embedding failure is reported and degrades the run (variants reuse the original vector; HyDE and
expansion fall back to the original query); it is never silent.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLM, LLMTask, Message, parse_json_reply
from retrivex.providers.llm.prompts import (
    build_expansion_messages,
    build_hyde_messages,
    build_multi_query_messages,
)
from retrivex.providers.metering import is_paid
from retrivex.retrieval.base import (
    DEFAULT_VARIANTS,
    MAX_VARIANTS,
    AugmentationKind,
    AugmentationResult,
    EmbedFailure,
    RetrievalError,
    RetrievalRequest,
    RetrievalResult,
    RetrievedChunk,
    SearchBackend,
)
from retrivex.retrieval.ensemble import rrf_fuse

if TYPE_CHECKING:
    from retrivex.retrieval.strategies import Strategy

logger = logging.getLogger(__name__)

AUGMENT_MAX_TOKENS = 300
MIN_VARIANT_CHARS = 4  # a variant of 3 characters or fewer is dropped
CACHE_MAX_ENTRIES = 1000
CACHE_TTL_SECONDS = 3600.0
HYDE_PREVIEW_CHARS = 200
EMBED_ATTEMPTS = 2

# Strategy names that wrap a base strategy with an augmentation (registry keys).
AUGMENTED_STRATEGIES: dict[str, AugmentationKind] = {
    "multi_query": "multi_query",
    "hyde": "hyde",
    "query_expansion": "expansion",
}
_TASKS: dict[AugmentationKind, LLMTask] = {
    "multi_query": LLMTask.MULTI_QUERY,
    "hyde": LLMTask.HYDE,
    "expansion": LLMTask.QUERY_EXPANSION,
}
_FENCE_RE = re.compile(r"^```(?:\w+)?\s*(.*?)\s*```$", re.DOTALL)
_BULLET_RE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s*")


@dataclass(frozen=True)
class CachedReply:
    text: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None = 0.0  # None when the provider reported no usage or has no price


class TTLCache:
    """A small LRU cache whose entries also expire (`ttl` seconds). The clock is injectable."""

    def __init__(
        self,
        max_entries: int = CACHE_MAX_ENTRIES,
        ttl: float = CACHE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_entries = max_entries
        self.ttl = ttl
        self._clock = clock
        self._items: OrderedDict[tuple[str, ...], tuple[float, CachedReply]] = OrderedDict()

    def get(self, key: tuple[str, ...]) -> CachedReply | None:
        entry = self._items.get(key)
        if entry is None:
            return None
        stored_at, value = entry
        if self._clock() - stored_at >= self.ttl:
            del self._items[key]
            return None
        self._items.move_to_end(key)
        return value

    def put(self, key: tuple[str, ...], value: CachedReply) -> None:
        self._items[key] = (self._clock(), value)
        self._items.move_to_end(key)
        while len(self._items) > self.max_entries:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()

    def __len__(self) -> int:
        return len(self._items)


DEFAULT_CACHE = TTLCache()


def cache_key(task: LLMTask, provider: str, model: str, params: str, query: str) -> tuple[str, ...]:
    return (task.value, provider, model, params, query)


def _strip_fence(text: str) -> str:
    stripped = text.strip()
    match = _FENCE_RE.match(stripped)
    return match.group(1) if match else stripped


def parse_variants(reply: str, query: str, n: int) -> list[str]:
    """The queries to retrieve with: the original first, then the rewrites, at most `n` in all.

    Code fences are removed; a JSON list of strings is read, else the reply is read line by line
    (bullets and numbering dropped). Items of 3 characters or fewer and repeats are dropped."""
    body = _strip_fence(reply)
    items: list[str] = []
    try:
        parsed: Any = parse_json_reply(body)
    except json.JSONDecodeError:
        items = [_BULLET_RE.sub("", line).strip().strip("\"',") for line in body.splitlines()]
    else:
        if isinstance(parsed, list):
            items = [str(i).strip() for i in parsed if isinstance(i, str)]
        elif isinstance(parsed, dict):  # {"queries": [...]} and similar
            items = [str(i).strip() for v in parsed.values() if isinstance(v, list) for i in v]
    out = [query]
    seen = {query.strip().lower()}
    for item in items:
        if len(item) < MIN_VARIANT_CHARS or item.lower() in seen:
            continue
        seen.add(item.lower())
        out.append(item)
    return out[:n]


def _source(provider: str) -> str:
    return "fake" if provider == "fake" else "llm"


class Augmenter:
    """Writes the augmented queries with an LLM (`QueryAugmenter`)."""

    def __init__(
        self, llm: LLM, *, model: str | None = None, cache: TTLCache | None = None
    ) -> None:
        self.llm = llm
        self.model = model
        self.cache = cache if cache is not None else DEFAULT_CACHE

    def _failed(
        self,
        kind: AugmentationKind,
        query: str,
        error: str,
        *,
        calls: int,
        latency_ms: float,
        cost_usd: float | None,
        metadata: dict[str, Any] | None = None,
    ) -> AugmentationResult:
        return AugmentationResult(
            kind=kind,
            status="failed",
            queries=(query,),
            error=error,
            source=_source(self.llm.provider),  # type: ignore[arg-type]
            provider=self.llm.provider,
            model=self.model or self.llm.default_model,
            cost_usd=cost_usd,
            calls=calls,
            latency_ms=latency_ms,
            metadata={"original_query": query, **(metadata or {})},
        )

    async def generate(
        self, kind: AugmentationKind, query: str, variants: int = DEFAULT_VARIANTS
    ) -> AugmentationResult:
        n = max(1, min(variants, MAX_VARIANTS))
        provider = self.llm.provider
        model = self.model or self.llm.default_model
        label = _source(provider)
        if not query.strip() or (kind == "multi_query" and n == 1):
            return AugmentationResult(  # nothing to write: the original query is the only query
                kind=kind,
                status="ok",
                queries=(query,),
                source=label,  # type: ignore[arg-type]
                provider=provider,
                model=model,
                metadata={"original_query": query, "augmented_queries": [query]},
            )
        if kind == "multi_query":
            messages: list[Message] = build_multi_query_messages(query, n - 1)
            params = f"n={n}"
        elif kind == "hyde":
            messages, params = build_hyde_messages(query), ""
        else:
            messages, params = build_expansion_messages(query), ""
        task = _TASKS[kind]
        key = cache_key(task, provider, model, params, query)
        started = time.perf_counter()
        reply = self.cache.get(key)
        cached = reply is not None
        calls = 0
        if reply is None:
            try:
                result = await self.llm.complete(
                    messages,
                    task=task,
                    model=self.model,
                    temperature=0.0,
                    max_tokens=AUGMENT_MAX_TOKENS,
                )
            except ProviderError as exc:
                logger.warning(
                    "query augmentation failed",
                    extra={"kind": kind, "provider": provider, "reason": exc.reason},
                )
                return self._failed(
                    kind,
                    query,
                    f"{exc.reason}: {exc.message}",
                    calls=1,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    # no reply, so no usage: a paid call may still have been billed
                    cost_usd=None if is_paid(provider) else 0.0,
                )
            calls = 1
            reply = CachedReply(
                result.text,
                result.provider,
                result.model,
                result.usage.prompt_tokens,
                result.usage.completion_tokens,
                result.cost_usd,
            )
        latency = (time.perf_counter() - started) * 1000.0
        spent = 0.0 if cached else reply.cost_usd
        meta: dict[str, Any] = {"original_query": query}
        if kind == "multi_query":
            queries = parse_variants(reply.text, query, n)
            if len(queries) < 2:
                return self._failed(
                    kind,
                    query,
                    "the reply had no usable query variants",
                    calls=calls,
                    cost_usd=spent,
                    latency_ms=latency,
                )
            meta["augmented_queries"] = queries
        elif kind == "hyde":
            text = " ".join(_strip_fence(reply.text).split())
            if not text:
                return self._failed(
                    kind,
                    query,
                    "the reply was empty",
                    calls=calls,
                    latency_ms=latency,
                    cost_usd=spent,
                )
            queries = [text]
            meta["hyde_document"] = text[:HYDE_PREVIEW_CHARS]
        else:
            text = " ".join(_strip_fence(reply.text).split())
            if not text:
                return self._failed(
                    kind,
                    query,
                    "the reply was empty",
                    calls=calls,
                    latency_ms=latency,
                    cost_usd=spent,
                )
            if query.strip().lower() not in text.lower():
                text = f"{query.strip()} {text}"
            queries = [text]
            meta["expanded_query"] = text
        if not cached:
            self.cache.put(key, reply)
        return AugmentationResult(
            kind=kind,
            status="ok",
            queries=tuple(queries),
            source=_source(reply.provider),  # type: ignore[arg-type]
            provider=reply.provider,
            model=reply.model,
            prompt_tokens=0 if cached else reply.prompt_tokens,
            completion_tokens=0 if cached else reply.completion_tokens,
            cost_usd=spent,
            cached=cached,
            latency_ms=latency,
            calls=calls,
            metadata=meta,
        )


# --- retrieval over augmented queries ------------------------------------------------------------


async def embed_with_retry(request: RetrievalRequest, texts: list[str]) -> list[list[float]] | None:
    """Vectors for `texts`, one retry on `EmbedFailure`; None when there is no embedder or both
    attempts failed."""
    if request.embed is None:
        return None
    for _ in range(EMBED_ATTEMPTS):
        try:
            vectors = await request.embed(texts)
        except EmbedFailure:
            continue
        if len(vectors) == len(texts):
            return vectors
    return None


def _restage(chunks: list[RetrievedChunk], stage: str) -> list[RetrievedChunk]:
    return [c.with_(stage=stage) for c in chunks]


async def run_augmented(
    backend: SearchBackend,
    request: RetrievalRequest,
    augmentation: AugmentationResult,
    base: Strategy,
    *,
    stage: str,
) -> RetrievalResult:
    """Retrieve with `base` over the augmented queries of `augmentation` (see the module doc)."""
    notes: list[str] = []
    if augmentation.status == "failed":
        notes.append(f"augmentation failed ({augmentation.error}): the original query was used")
        result = await base(backend, request)
        return RetrievalResult(
            _restage(result.chunks, stage),
            stage,
            "degraded",
            (*notes, *result.notes),
            result.legs,
        )
    kind = augmentation.kind
    if kind == "multi_query":
        return await _run_multi_query(backend, request, augmentation, base, stage)
    text = augmentation.queries[0]
    vectors = await embed_with_retry(request, [text])
    if vectors is None:
        notes.append(
            f"the {kind} text could not be embedded: the original query and embedding were used"
        )
        sub = request
    elif kind == "hyde":
        sub = replace(request, query_vector=vectors[0])
    else:
        sub = replace(request, query=text, query_vector=vectors[0])
    result = await base(backend, sub)
    return RetrievalResult(
        _restage(result.chunks, stage),
        stage,
        "degraded" if notes or result.status == "degraded" else "ok",
        (*notes, *result.notes),
        result.legs,
    )


async def _run_multi_query(
    backend: SearchBackend,
    request: RetrievalRequest,
    augmentation: AugmentationResult,
    base: Strategy,
    stage: str,
) -> RetrievalResult:
    queries = list(augmentation.queries)
    notes: list[str] = []
    degraded = False
    vectors: list[list[float]] | None = None
    if len(queries) > 1:
        vectors = await embed_with_retry(request, queries[1:])
        if vectors is None:
            degraded = True
            notes.append("the query variants could not be embedded: the original embedding is used")
    lists: list[list[RetrievedChunk]] = []
    legs: list[str] = []
    for i, text in enumerate(queries):
        if i == 0:
            sub = request
        else:
            vector = vectors[i - 1] if vectors is not None else request.query_vector
            sub = replace(request, query=text, query_vector=vector)
        try:
            result = await base(backend, sub)
        except RetrievalError as exc:
            if i == 0:
                raise
            degraded = True
            notes.append(f"variant {i} was skipped: {exc.reason}")
            continue
        lists.append(result.chunks)
        legs.extend(leg for leg in result.legs if leg not in legs)
        if result.status == "degraded" and i == 0:
            degraded = True
            notes.extend(result.notes)
    fused = rrf_fuse(
        lists,
        k=request.rrf_k,
        top_k=request.top_k,
        stage=stage,
        labels=[f"q{i}" for i in range(len(lists))],
    )
    return RetrievalResult(
        fused, stage, "degraded" if degraded else "ok", tuple(notes), tuple(legs)
    )


def augmented_strategy(name: str, kind: AugmentationKind) -> Strategy:
    """The registry strategy `name`: `request.base_method` (default hybrid) with `kind` applied.
    Needs `request.augmenter`; without it the request is refused (`llm_required`)."""

    async def strategy(backend: SearchBackend, request: RetrievalRequest) -> RetrievalResult:
        from retrivex.retrieval import registry

        if request.augmenter is None:
            raise RetrievalError(
                "llm_required",
                f"Retrieval strategy '{name}' needs a language model, and none was provided",
                strategy=name,
            )
        base_name = registry.resolve_name(request.base_method)
        if base_name in AUGMENTED_STRATEGIES:
            raise RetrievalError(
                "invalid_base_method",
                f"'{base_name}' cannot be the base of '{name}'",
                strategy=name,
                base_method=request.base_method,
            )
        base = registry.get_strategy(base_name)
        augmentation = await request.augmenter.generate(kind, request.query, request.variants)
        return await run_augmented(backend, request, augmentation, base, stage=name)

    strategy.__name__ = name
    return strategy


multi_query = augmented_strategy("multi_query", "multi_query")
hyde = augmented_strategy("hyde", "hyde")
query_expansion = augmented_strategy("query_expansion", "expansion")
