"""Evaluation metrics (F-EVL-01 .. F-EVL-07).

Relevance labels are booleans; an int counts as true when it is greater than 0 (`to_label`). A
metric that needs labels is evaluable only when every chunk has one: an unlabelled chunk is never
coerced to false, on any endpoint.

Ranking metrics (`average_precision`, `hit_rate_at_k`, `reciprocal_rank`, `ndcg_at_k`,
`recall_at_k`) are pure functions of a ranked list of bools. `faithfulness` and `context_recall`
use the LLM (claims, then a yes/no check of each claim against the whole merged context);
`answer_relevancy` uses an embedder.
"""

import asyncio
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from retrivex.errors import AppError, is_spending_limit
from retrivex.evaluation.prompts import build_extract_claims_messages, build_verify_claim_messages
from retrivex.evaluation.schemas import MetricResult, errored, ok, skipped
from retrivex.providers.embeddings.base import Embedder
from retrivex.providers.errors import EmptyReplyError
from retrivex.providers.llm.base import LLM, LLMResult, LLMTask, parse_json_reply
from retrivex.providers.metering import is_paid

DEFAULT_TOP_K = 5
CLAIMS_MAX_TOKENS = 2048
# Room for a model that thinks first: with a tiny cap its <think> block never closes. A model that
# answers as asked stops after one word.
VERDICT_MAX_TOKENS = 512
APPROX_CHARS_PER_TOKEN = 4  # embedding cost estimate, as in the query trace
MAX_CLAIMS = 40  # a text with more claims is cut here and the result says so
CLAIM_CONCURRENCY = 5

RelevanceLabel = bool | int | None


@dataclass(frozen=True)
class MetricInfo:
    name: str
    description: str
    value_range: str
    needs_labels: bool = False
    needs_ground_truth: bool = False
    needs_llm: bool = False
    needs_embedder: bool = False
    uses_top_k: bool = False
    default: bool = False  # in the default set when `metrics` is omitted


METRICS: tuple[MetricInfo, ...] = (
    MetricInfo(
        "faithfulness",
        "Supported claims / total claims of the answer, checked against the retrieved context.",
        "0-1",
        needs_llm=True,
        default=True,
    ),
    MetricInfo(
        "answer_relevancy",
        "Cosine similarity of the question and answer embeddings, clamped to 0-1.",
        "0-1",
        needs_embedder=True,
        default=True,
    ),
    MetricInfo(
        "context_precision",
        "Average precision over the ranked chunk labels (no cutoff).",
        "0-1",
        needs_labels=True,
    ),
    MetricInfo(
        "context_recall",
        "Ground-truth claims entailed by the retrieved context / total ground-truth claims.",
        "0-1",
        needs_ground_truth=True,
        needs_llm=True,
    ),
    MetricInfo(
        "hit_rate",
        "1 when any of the first top_k chunks is relevant, else 0.",
        "0 or 1",
        needs_labels=True,
        uses_top_k=True,
    ),
    MetricInfo(
        "mrr",
        "1 / rank of the first relevant chunk over the whole list; 0 when none.",
        "0-1",
        needs_labels=True,
    ),
    MetricInfo(
        "mrr@k",
        "Reciprocal rank of the first relevant chunk within the first top_k; 0 when none.",
        "0-1",
        needs_labels=True,
        uses_top_k=True,
    ),
    MetricInfo(
        "ndcg@k",
        "Normalised discounted cumulative gain of the first top_k chunks (binary gain). Not "
        "evaluable when no chunk is relevant.",
        "0-1",
        needs_labels=True,
        uses_top_k=True,
    ),
    MetricInfo(
        "recall@k",
        "Relevant chunks in the first top_k / relevant chunks in the list. Not evaluable when no "
        "chunk is relevant.",
        "0-1",
        needs_labels=True,
        uses_top_k=True,
    ),
)
METRIC_NAMES = tuple(m.name for m in METRICS)
INFO = {m.name: m for m in METRICS}
LABEL_METRICS = tuple(m.name for m in METRICS if m.needs_labels)


# --- labels and ranking metrics (pure) ---------------------------------------------------------


def to_label(value: RelevanceLabel) -> bool | None:
    """The label rule: a bool is itself, an int is true when > 0, None is unlabelled."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    return value > 0


def average_precision(labels: list[bool]) -> float:
    """Sum over relevant positions k of (relevant up to k) / k, divided by the relevant count;
    0.0 when nothing is relevant. Whole list, no cutoff."""
    hits = 0
    total = 0.0
    for position, relevant in enumerate(labels, start=1):
        if relevant:
            hits += 1
            total += hits / position
    return total / hits if hits else 0.0


def hit_rate_at_k(labels: list[bool], k: int) -> float:
    return 1.0 if any(labels[:k]) else 0.0


def reciprocal_rank(labels: list[bool], k: int | None = None) -> float:
    """1 / position of the first relevant chunk (within the first `k` when given); 0.0 if none."""
    for position, relevant in enumerate(labels[:k] if k is not None else labels, start=1):
        if relevant:
            return 1.0 / position
    return 0.0


def ndcg_at_k(labels: list[bool], k: int) -> float | None:
    """DCG of the first k with gain 1 / log2(position + 1), over the ideal DCG (all relevant
    chunks first). None when no chunk is relevant (the ideal DCG is 0)."""
    relevant_total = sum(labels)
    if relevant_total == 0:
        return None
    dcg = sum(1.0 / math.log2(i + 1) for i, r in enumerate(labels[:k], start=1) if r)
    ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(k, relevant_total) + 1))
    return dcg / ideal


def recall_at_k(labels: list[bool], k: int) -> float | None:
    """Relevant in the first k over relevant in the list; None when none is relevant."""
    relevant_total = sum(labels)
    if relevant_total == 0:
        return None
    return sum(labels[:k]) / relevant_total


def label_metric(
    name: str, raw_labels: Sequence[RelevanceLabel], top_k: int = DEFAULT_TOP_K
) -> MetricResult:
    """A label-based metric over the chunks in rank order; `skipped` unless every chunk has a
    label."""
    if name not in LABEL_METRICS:
        raise ValueError(f"'{name}' is not a label metric")
    labelled = [to_label(v) for v in raw_labels]
    missing = sum(1 for v in labelled if v is None)
    if not labelled or missing == len(labelled):
        return skipped(name, "no relevance labels were given", chunks=len(labelled))
    if missing:
        return skipped(
            name,
            f"{missing} of {len(labelled)} chunks have no relevance label; "
            "a label metric needs every chunk labelled",
            chunks=len(labelled),
            unlabelled=missing,
        )
    labels = [bool(v) for v in labelled]
    info = {"chunks": len(labels), "relevant": sum(labels)}
    if INFO[name].uses_top_k:
        info["k"] = top_k
    value: float | None
    match name:
        case "context_precision":
            value = average_precision(labels)
        case "hit_rate":
            value = hit_rate_at_k(labels, top_k)
        case "mrr":
            value = reciprocal_rank(labels)
        case "mrr@k":
            value = reciprocal_rank(labels, top_k)
        case "ndcg@k":
            value = ndcg_at_k(labels, top_k)
        case _:
            value = recall_at_k(labels, top_k)
    if value is None:
        return skipped(name, "no chunk is labelled relevant, so the ideal ranking is empty", **info)
    return ok(name, value, **info)


# --- answer relevancy --------------------------------------------------------------------------


def cosine_clamped(a: list[float], b: list[float]) -> float | None:
    """Cosine similarity clamped to [0, 1]; None for a zero vector or a non-finite result."""
    va, vb = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom == 0.0:
        return None
    similarity = float(np.dot(va, vb)) / denom
    if not math.isfinite(similarity) or not math.isfinite(denom):
        return None  # a NaN would be clamped to 1.0
    return max(0.0, min(1.0, similarity))


def _embedding_cost(embedder: Embedder, *texts: str) -> float | None:
    """Estimated USD of embedding `texts`; None when the embedder has no price."""
    price: float | None = getattr(embedder, "price_per_million_tokens", None)
    if price is None:
        return None
    tokens = sum(math.ceil(len(t) / APPROX_CHARS_PER_TOKEN) for t in texts)
    return tokens * price / 1e6


async def answer_relevancy(embedder: Embedder, question: str, answer: str) -> MetricResult:
    name = "answer_relevancy"
    if not answer.strip():
        return skipped(name, "the answer is empty")
    if not question.strip():
        return skipped(name, "the question is empty")
    try:
        q_vec = await embedder.embed_query(question)
        a_vec = (await embedder.embed_documents([answer]))[0]
    except AppError as exc:
        if is_spending_limit(exc):
            raise  # a spending limit stops the work; it is not a result of this metric
        # One of the two calls may have been billed: a paid embedder's cost is then unknown.
        free = _embedding_cost(embedder, question, answer) == 0.0
        return errored(
            name,
            f"embedding failed: {exc.message}",
            provider=embedder.provider,
            cost_usd=0.0 if free else None,
        )
    cost = _embedding_cost(embedder, question, answer)
    similarity = cosine_clamped(q_vec, a_vec)
    if similarity is None:
        return errored(
            name,
            "an embedding has zero norm or a non-finite value",
            provider=embedder.provider,
            cost_usd=cost,
        )
    return ok(name, similarity, provider=embedder.provider, model=embedder.model_id, cost_usd=cost)


# --- claim-based metrics -----------------------------------------------------------------------

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]


@dataclass
class _Usage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = 0.0
    provider: str | None = None
    model: str | None = None

    def add(self, result: LLMResult) -> None:
        self.calls += 1
        self.prompt_tokens += result.usage.prompt_tokens
        self.completion_tokens += result.usage.completion_tokens
        self.cost_usd = (
            None
            if self.cost_usd is None or result.cost_usd is None
            else self.cost_usd + result.cost_usd
        )
        self.provider, self.model = result.provider, result.model

    def details(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "model": self.model,
            "llm_calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cost_usd": self.cost_usd,
        }


@dataclass
class _Claims:
    claims: list[str]
    source: str  # "llm" or "fallback" (sentence split)
    note: str | None = None
    total: int = 0
    usage: _Usage = field(default_factory=_Usage)


_THINK_BLOCK_RE = re.compile(r"\A\s*<(think|thinking)>.*?</\1>", re.DOTALL | re.IGNORECASE)


def strip_think(reply: str) -> str:
    """`reply` without the closed reasoning blocks a model may put first."""
    while match := _THINK_BLOCK_RE.match(reply):
        reply = reply[match.end() :]
    return reply


def parse_claims(reply: str) -> list[str] | None:
    """The claims of a JSON array of strings (fences and a leading think block stripped); [] when
    the model says the text holds no claim, None when the reply is not such an array."""
    try:
        value = parse_json_reply(strip_think(reply))
    except json.JSONDecodeError:
        return None
    if not isinstance(value, list) or not all(isinstance(c, str) for c in value):
        return None
    return [c.strip() for c in value if c.strip()]


_CITATION_RE = re.compile(r"[ \t]*\[(\d+(?:\s*,\s*\d+)*)\]")


def strip_citations(text: str, passages: int) -> str:
    """`text` without its citation markers: `[n]` / `[n, m]` naming passages 1..`passages`. Any
    other bracketed number (`argv[0]`) stays."""

    def drop(match: re.Match[str]) -> str:
        cited = all(1 <= int(n) <= passages for n in match.group(1).split(","))
        return "" if cited else match.group(0)

    return _CITATION_RE.sub(drop, text).strip()


async def extract_claims(llm: LLM, text: str, *, model: str | None, usage: _Usage) -> _Claims:
    """LLM claims; a reply that is not a JSON array of strings falls back to a sentence split,
    and says so. A provider error propagates to the caller."""
    result = await llm.complete(
        build_extract_claims_messages(text),
        task=LLMTask.EXTRACT_CLAIMS,
        model=model,
        temperature=0.0,
        max_tokens=CLAIMS_MAX_TOKENS,
    )
    usage.add(result)
    claims = parse_claims(result.text)
    source, note = "llm", None
    if claims is None:
        claims = split_sentences(text)
        source, note = (
            "fallback",
            "the claim reply was not a JSON array of strings; split into sentences",
        )
    return _Claims(claims=claims, source=source, note=note, total=len(claims), usage=usage)


# Emphasis and quoting a model may put anywhere around its verdict, and what may precede it.
_VERDICT_MARKUP_RE = re.compile(r"[*_`\"']")
_VERDICT_PREFIX = "#>-([ \t\r\n"
_VERDICT_LABEL_RE = re.compile(
    r"(?:(?:the\s+)?(?:final\s+)?(?:answer|verdict)(?:\s+is)?|supported)\s*[:?=]"
    r"|(?:the\s+)?(?:final\s+)?(?:answer|verdict)\s+is\s",
    re.IGNORECASE,
)
_BOTH_RE = re.compile(r"(?:yes|no)\s*(?:/|\bor\b|\band\b)\s*(?:yes|no)\b", re.IGNORECASE)
_YES_RE = re.compile(r"yes\b|supported(?=\s*(?:\Z|[^\w\s]|by\b))", re.IGNORECASE)
_NO_RE = re.compile(
    r"no\b(?!\s+(?:doubt|question|problem|issue))|not\s+supported\b|unsupported\b", re.IGNORECASE
)


def parse_verdict(reply: str) -> bool | None:
    """True (supported), False (not supported), or None when the reply says neither clearly: it
    is never taken as "no"."""
    text = _VERDICT_MARKUP_RE.sub("", strip_think(reply)).lstrip(_VERDICT_PREFIX)
    while match := _VERDICT_LABEL_RE.match(text):
        text = text[match.end() :].lstrip(_VERDICT_PREFIX)
    if _BOTH_RE.match(text):
        return None
    if _YES_RE.match(text):
        return True
    return False if _NO_RE.match(text) else None


def is_supported(reply: str) -> bool:
    """A clear yes. Not the opposite of a clear no: see `parse_verdict`."""
    return parse_verdict(reply) is True


async def _claim_score(
    llm: LLM, name: str, text: str, passages: list[str], *, model: str | None, empty_reason: str
) -> MetricResult:
    if not text.strip():
        return skipped(name, empty_reason)
    context = [p for p in passages if p.strip()]
    if not context:
        return skipped(name, "the retrieved context is empty")
    usage = _Usage()
    source: dict[str, object] = {}
    try:
        extracted = await extract_claims(llm, text, model=model, usage=usage)
        claims = extracted.claims[:MAX_CLAIMS]
        source["claim_source"] = extracted.source
        if extracted.note:
            source["claim_note"] = extracted.note
        if extracted.total > len(claims):
            source["claims_total"] = extracted.total
            source["claims_truncated"] = True
        gate = asyncio.Semaphore(CLAIM_CONCURRENCY)

        async def check(claim: str) -> bool | None:
            async with gate:
                result = await llm.complete(
                    build_verify_claim_messages(claim, context),
                    task=LLMTask.VERIFY_CLAIM,
                    model=model,
                    temperature=0.0,
                    max_tokens=VERDICT_MAX_TOKENS,
                )
            usage.add(result)
            return parse_verdict(result.text)

        # Every check is waited for, so the cost of the ones still running is counted.
        outcomes = await asyncio.gather(*(check(c) for c in claims), return_exceptions=True)
        failures = [o for o in outcomes if isinstance(o, BaseException)]
        if failures:
            if any(isinstance(f, EmptyReplyError) for f in failures) and is_paid(llm.provider):
                usage.cost_usd = None
            raise next(
                (f for f in failures if isinstance(f, AppError) and is_spending_limit(f)),
                failures[0],
            )
    except AppError as exc:
        if is_spending_limit(exc):
            raise
        if isinstance(exc, EmptyReplyError) and is_paid(llm.provider):
            usage.cost_usd = None  # billed, and its usage was not returned
        return errored(name, f"model call failed: {exc.message}", **usage.details(), **source)
    if not claims:
        return skipped(name, "the text holds no claims", **usage.details(), **source)
    verdicts = [o for o in outcomes if isinstance(o, bool)]
    details = {**usage.details(), "claims": len(claims), "supported": sum(verdicts), **source}
    unknown = len(claims) - len(verdicts)
    if unknown:
        return errored(
            name,
            f"{unknown} of {len(claims)} claim verdicts were neither yes nor no",
            **details,
            unknown_verdicts=unknown,
        )
    return ok(name, sum(verdicts) / len(claims), **details)


async def faithfulness(
    llm: LLM, answer: str, context: list[str], *, model: str | None = None
) -> MetricResult:
    """Supported claims / claims of the answer. An empty answer is skipped, never 1.0. Citation
    markers are removed first: they are not claims."""
    return await _claim_score(
        llm,
        "faithfulness",
        strip_citations(answer, len(context)),
        context,
        model=model,
        empty_reason="the answer is empty",
    )


async def context_recall(
    llm: LLM, ground_truth: str | None, context: list[str], *, model: str | None = None
) -> MetricResult:
    """Ground-truth claims entailed by the context / ground-truth claims. No or empty ground truth
    is skipped (the endpoints reject an explicit request without it)."""
    return await _claim_score(
        llm,
        "context_recall",
        ground_truth or "",
        context,
        model=model,
        empty_reason="no ground truth was given",
    )
