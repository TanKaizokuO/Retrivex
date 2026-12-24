"""Synthetic QA generator (X-BEN-02; RESEARCH.md section 4 item 5).

Two modes, both labelled in the result:

- offline (`generate_offline`): deterministic. Informative sentences are picked by length and
  entity density (capitalised names, numbers, identifiers), spread over the documents in turn, and
  turned into template questions. No model is called; items have `source="synthetic"`.
- LLM (`generate_with_llm`): task `synth_qa`. The reply is validated as JSON, each evidence quote is
  re-checked against the passage text (whitespace-normalised), and pairs whose quote is not found
  are dropped and counted, never kept. With the offline `fake` model the handler reuses the offline
  generator, so results stay deterministic and are labelled `provider="fake"`.

Synthetic labels track a real golden set only roughly; reports say which items are synthetic.
"""

import hashlib
import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import anyio.to_thread
from pydantic import BaseModel, ConfigDict, RootModel

from retrivex.bench.golden import (
    MAX_QUOTE_CHARS,
    MIN_EVIDENCE_CHARS,
    GoldenItem,
    NormalisedText,
)
from retrivex.bench.prompts import build_synth_messages
from retrivex.providers.llm.base import LLM, LLMResult, LLMTask, Message, complete_json

MIN_SENTENCE_CHARS = 40
MAX_SENTENCE_CHARS = 300
MIN_SENTENCE_WORDS = 6
MAX_PASSAGE_CHARS = 3000
PAIRS_PER_CALL = 2
MAX_TOPIC_WORDS = 3
# Bounds on the model calls of one synthesis (`max_llm_calls`).
SPARE_CALLS = 4
CALLS_PER_PASSAGE = 2  # `complete_json` retries once
MAX_BARREN_PASSAGES = 3  # in a row, without a usable pair

_BOUNDARY_RE = re.compile(r"(?<=[.!?])\s+")
_NUMBERING_RE = re.compile(r"^\d+(?:\.\d+)*\.?\s+")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_'-]*")
_NUMBER_RE = re.compile(r"\d")
_IDENTIFIER_RE = re.compile(r"`[^`]+`|\b\w+_\w+\b|\b[a-z]+[A-Z]\w*\b")
_STOPWORD_TEXT = (
    "about after again all also and are because been before being between both but can "
    "could does each every for from has have how into its may more most must not only "
    "other our out over shall should some such than that the their them then there these "
    "they this those to was were what when where which while who will with would you your "
)
_STOPWORDS = frozenset(_STOPWORD_TEXT.split())


@dataclass(frozen=True)
class Candidate:
    doc: str
    start: int
    end: int
    text: str
    score: float


@dataclass
class SynthesisResult:
    """Generated items plus how they were made. `mode` is `offline` or `llm`; `provider` is
    `offline` or the model provider (`fake` is labelled). `rejected` counts model pairs dropped
    because the evidence quote was not found or was too short."""

    items: list[GoldenItem]
    mode: Literal["offline", "llm"]
    provider: str
    rejected: int = 0
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = 0.0
    errors: list[str] = field(default_factory=list)


# -- offline -----------------------------------------------------------


def _sentences(text: str) -> list[tuple[int, int]]:
    """`(start, end)` offsets of the plain sentences of `text`, skipping tables, code fences and
    headings. A sentence never spans a line break."""
    out: list[tuple[int, int]] = []
    in_fence = False
    offset = 0
    for line in text.splitlines(keepends=True):
        line_start = offset
        offset += len(line)
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence or not stripped or stripped.startswith(("|", "#")):
            continue
        position = 0
        for boundary in [*_BOUNDARY_RE.finditer(line), None]:
            stop = boundary.start() if boundary else len(line)
            segment = line[position:stop]
            lead = len(segment) - len(segment.lstrip(" \t-*>"))
            numbering = _NUMBERING_RE.match(segment[lead:])
            lead += numbering.end() if numbering else 0
            end = position + len(segment.rstrip())
            if end > position + lead:
                out.append((line_start + position + lead, line_start + end))
            position = boundary.end() if boundary else len(line)
    return out


def _score(sentence: str) -> float:
    words = _WORD_RE.findall(sentence)
    if len(words) < MIN_SENTENCE_WORDS:
        return 0.0
    capitalised = sum(1 for w in words[1:] if w[0].isupper())
    numbers = len(_NUMBER_RE.findall(sentence))
    identifiers = len(_IDENTIFIER_RE.findall(sentence))
    entities = capitalised + min(numbers, 3) + identifiers
    density = entities / len(words)
    length = min(len(sentence), 200) / 200
    return round(length + 2.0 * density, 6)


def candidates(doc: str, text: str) -> list[Candidate]:
    """Informative sentences of one document, best first (ties by position)."""
    found: list[Candidate] = []
    for start, end in _sentences(text):
        sentence = text[start:end]
        if not MIN_SENTENCE_CHARS <= len(sentence) <= MAX_SENTENCE_CHARS:
            continue
        if len(sentence) < MIN_EVIDENCE_CHARS:
            continue
        score = 0.0 if sentence.isupper() else _score(sentence)
        if score > 0:
            found.append(Candidate(doc, start, end, sentence, score))
    return sorted(found, key=lambda c: (-c.score, c.start))


def topic_words(sentence: str) -> list[str]:
    """The longest content words of the sentence, in reading order (at most three)."""
    seen: dict[str, int] = {}
    for position, word in enumerate(_WORD_RE.findall(sentence)):
        key = word.lower().strip("'-")
        if len(key) >= 4 and key not in _STOPWORDS and key not in seen:
            seen[key] = position
    longest = sorted(seen, key=lambda w: (-len(w), seen[w]))[:MAX_TOPIC_WORDS]
    return sorted(longest, key=lambda w: seen[w])


def doc_label(doc: str) -> str:
    stem = doc.rsplit(".", 1)[0]
    return re.sub(r"[_\-]+", " ", stem).strip() or doc


def template_question(doc: str, sentence: str) -> str:
    words = topic_words(sentence)
    topic = (
        ", ".join(words[:-1]) + " and " + words[-1] if len(words) > 1 else "".join(words)
    ) or "this topic"
    label = doc_label(doc)
    if _NUMBER_RE.search(sentence):
        return f"Which figure does the {label} give for {topic}?"
    return f"What does the {label} say about {topic}?"


def _item_id(doc: str, key: str) -> str:
    return "synth-" + hashlib.sha256(f"{doc}:{key}".encode()).hexdigest()[:10]


def _to_item(cand: Candidate, group: str) -> GoldenItem:
    return GoldenItem(
        id=_item_id(cand.doc, str(cand.start)),
        group=group,
        question=template_question(cand.doc, cand.text),
        answer=cand.text,
        evidence=[cand.text],
        doc=cand.doc,
        source="synthetic",
        kind="synthetic",
    )


def _with_spans(
    item: GoldenItem, texts: Mapping[str, str], documents: dict[str, NormalisedText]
) -> GoldenItem | None:
    """`item` with spans, or None when an evidence quote is not found exactly once in its
    document (the benchmark refuses a repeated one)."""
    doc = item.doc or ""
    if doc not in texts:
        return None
    if doc not in documents:
        documents[doc] = NormalisedText(texts[doc])
    spans = []
    for quote in item.evidence:
        span = documents[doc].resolve(quote, doc=doc)
        if span is None or documents[doc].repeats(quote):
            return None
        spans.append(span)
    return item.model_copy(update={"spans": spans})


def generate_offline(
    texts: Mapping[str, str], n: int, groups: Mapping[str, str] | None = None
) -> list[GoldenItem]:
    """Up to `n` deterministic items: the best sentence of each document in turn (documents in
    name order), then the next best, until `n` or every candidate is used."""
    pools = {doc: candidates(doc, text) for doc, text in sorted(texts.items())}
    chosen: list[GoldenItem] = []
    seen_questions: set[str] = set()
    documents: dict[str, NormalisedText] = {}
    depth = 0
    while len(chosen) < n and any(len(pool) > depth for pool in pools.values()):
        for doc, pool in pools.items():
            if len(chosen) >= n:
                break
            if len(pool) <= depth:
                continue
            item = _to_item(pool[depth], (groups or {}).get(doc, "synthetic"))
            key = item.question.casefold()
            if key in seen_questions:
                continue
            resolved = _with_spans(item, texts, documents)
            if resolved is not None:
                seen_questions.add(key)
                chosen.append(resolved)
        depth += 1
    return chosen


# -- LLM -----------------------------------------------------------


class SynthPair(BaseModel):
    model_config = ConfigDict(extra="ignore")

    question: str
    answer: str
    evidence: str


class SynthReply(RootModel[list[SynthPair]]):
    """The JSON array the model replies with."""


def passages(texts: Mapping[str, str]) -> list[tuple[str, str]]:
    """`(doc, passage)` windows of at most `MAX_PASSAGE_CHARS`, cut at line breaks, taken from the
    documents in turn so that a small `n` still covers several documents."""
    per_doc: list[list[tuple[str, str]]] = []
    for doc, text in sorted(texts.items()):
        windows: list[tuple[str, str]] = []
        current: list[str] = []
        size = 0
        for line in text.splitlines(keepends=True):
            if size + len(line) > MAX_PASSAGE_CHARS and current:
                windows.append((doc, "".join(current).strip()))
                current, size = [], 0
            current.append(line)
            size += len(line)
        if "".join(current).strip():
            windows.append((doc, "".join(current).strip()))
        per_doc.append([w for w in windows if len(w[1]) >= MIN_SENTENCE_CHARS])
    ordered: list[tuple[str, str]] = []
    for depth in range(max((len(w) for w in per_doc), default=0)):
        ordered.extend(w[depth] for w in per_doc if len(w) > depth)
    return ordered


def _keep_pairs(
    pairs: Sequence[SynthPair],
    doc: str,
    passage: str,
    texts: Mapping[str, str],
    group: str,
    documents: dict[str, NormalisedText],
    seen: set[str],
    result: SynthesisResult,
) -> None:
    """Add the pairs of one reply to `result`, or count them as rejected."""
    in_passage = NormalisedText(passage)
    for pair in pairs:
        quote = pair.evidence.strip()
        question = pair.question.strip()
        found = None
        if MIN_EVIDENCE_CHARS <= len(quote) <= MAX_QUOTE_CHARS:
            found = in_passage.resolve(quote)
        unstorable = "\x00" in question + pair.answer  # an item holds no NUL
        if not question or not pair.answer.strip() or found is None or unstorable:
            result.rejected += 1
            continue
        if question.casefold() in seen:
            continue
        item = GoldenItem(
            id=_item_id(doc, question),
            group=group,
            question=question,
            answer=pair.answer.strip(),
            evidence=[quote],
            doc=doc,
            source="synthetic",
            kind="synthetic",
        )
        resolved = _with_spans(item, texts, documents)
        if resolved is None:
            result.rejected += 1
            continue
        seen.add(question.casefold())
        result.items.append(resolved)


def max_llm_calls(n: int) -> int:
    """The most model calls `generate_with_llm` makes for `n` items, retries included. This is
    what a synthesis is estimated at."""
    return CALLS_PER_PASSAGE * math.ceil(n / PAIRS_PER_CALL) + SPARE_CALLS


class _CountedLLM:
    """Counts every call, failed ones too: they are charged like the others."""

    def __init__(self, llm: LLM) -> None:
        self._llm = llm
        self.provider = llm.provider
        self.default_model = llm.default_model
        self.calls = 0

    async def complete(self, messages: list[Message], **kwargs: Any) -> LLMResult:
        self.calls += 1
        return await self._llm.complete(messages, **kwargs)


async def generate_with_llm(
    llm: LLM,
    texts: Mapping[str, str],
    n: int,
    groups: Mapping[str, str] | None = None,
    *,
    model: str | None = None,
    before_call: Callable[[int, int], Awaitable[None]] | None = None,
) -> SynthesisResult:
    """Ask the model for pairs passage by passage until `n` valid items exist, at most
    `max_llm_calls(n)` calls, and no further after `MAX_BARREN_PASSAGES` passages in a row that
    gave nothing (a model that is down or does not reply in JSON).

    A pair is kept only when its evidence quote (at least 25 characters) is found in the passage
    text; others count in `rejected`. A reply that is not valid JSON after one retry is recorded in
    `errors` (never hidden) and that passage is skipped. `before_call(done, wanted)` runs before
    each model call (progress and cancellation hook of the job).
    """
    result = SynthesisResult(items=[], mode="llm", provider=llm.provider)
    seen: set[str] = set()
    documents: dict[str, NormalisedText] = {}
    counted = _CountedLLM(llm)
    barren = 0
    for doc, passage in passages(texts):
        if len(result.items) >= n:
            break
        if barren >= MAX_BARREN_PASSAGES:
            result.errors.append(f"stopped: {barren} passages in a row gave no usable question")
            break
        if counted.calls + CALLS_PER_PASSAGE > max_llm_calls(n):
            result.errors.append(f"stopped: the limit of {max_llm_calls(n)} model calls")
            break
        count = min(PAIRS_PER_CALL, n - len(result.items))
        if before_call is not None:
            await before_call(len(result.items), n)
        completion = await complete_json(
            counted,
            SynthReply,
            build_synth_messages(passage, count),
            fallback=SynthReply([]),
            task=LLMTask.SYNTH_QA,
            model=model,
        )
        result.llm_calls = counted.calls
        for call in completion.results:
            result.prompt_tokens += call.usage.prompt_tokens
            result.completion_tokens += call.usage.completion_tokens
            result.cost_usd = (
                None
                if result.cost_usd is None or call.cost_usd is None
                else result.cost_usd + call.cost_usd
            )
        if completion.source == "fallback":
            result.errors.append(f"{doc}: {completion.error}")
            barren += 1
            continue
        kept = len(result.items)
        await anyio.to_thread.run_sync(
            _keep_pairs,
            completion.value.root[:count],
            doc,
            passage,
            texts,
            (groups or {}).get(doc, "synthetic"),
            documents,
            seen,
            result,
        )
        barren = 0 if len(result.items) > kept else barren + 1
    result.items = result.items[:n]
    return result


def fake_reply(passage: str, count: int) -> list[dict[str, str]]:
    """What the offline fake model answers for a `synth_qa` prompt: the best sentences of the
    passage as pairs (used by `providers.llm.fake`)."""
    pairs: list[dict[str, str]] = []
    for cand in candidates("passage", passage)[:count]:
        pairs.append(
            {
                "question": template_question("passage", cand.text),
                "answer": cand.text,
                "evidence": cand.text,
            }
        )
    return pairs


__all__ = [
    "Candidate",
    "SynthReply",
    "SynthesisResult",
    "candidates",
    "fake_reply",
    "generate_offline",
    "generate_with_llm",
    "passages",
    "template_question",
]
