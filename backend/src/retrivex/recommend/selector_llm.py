"""LLM pipeline selector (F-REC-09).

The model picks techniques per stage from the vocabulary names that can run here and fit the
budget. Names it invents or may not use are reported in `rejected`, one primary per stage and the
minimum counts are enforced (short stages are filled from the rule engine and listed in
`adjustments`), and when the model fails, or its reply has no usable entry at all, the whole
selection is `engine.recommend`, with `source: "fallback"`. The rerank stage follows the embedding
model that is chosen, not the default one: its allowed names and its rules depend on it.
"""

import logging
import math
from collections.abc import Mapping, Sequence
from functools import partial
from typing import Any

from pydantic import BaseModel, ConfigDict

from retrivex.analysis.profiler_llm import public_error
from retrivex.providers.llm.base import LLM, LLMTask, complete_json
from retrivex.recommend import engine, evidence
from retrivex.recommend.prompts import build_select_messages
from retrivex.recommend.stages import Inputs, budget_gate, ranked_embeddings
from retrivex.recommend.vocabulary import (
    NONE_RERANKER,
    STAGES,
    Stage,
    Technique,
    Vocabulary,
    is_real_embedder,
)

logger = logging.getLogger(__name__)

MIN_AUGMENTATIONS: dict[Stage, int] = {
    "chunking": 1,
    "retrieval": 2,
    "reranking": 1,
    "embedding": 0,
}
MIN_WHY_NOT = 5
MAX_WHY_NOT = 12
MAX_ITEMS_PER_STAGE = 8
MAX_REASON_CHARS = 500
MAX_NAME_CHARS = 80
MAX_CONFIG_KEYS = 10
FALLBACK_CONFIDENCE = 0.7  # a stage with no usable entry
FILL_CONFIDENCE = 0.5  # an augmentation added to reach the minimum
SELECT_TEMPERATURE = 0.3
SELECT_MAX_TOKENS = 3000
# Rerankers that score by words here: `contextual` and `cascade` both default to BM25.
WORD_BASED_RERANKERS = ("bm25", "flashrank", "contextual", "cascade")
WORD_BASED_REASON = (
    "scores by words (BM25) by default, which lowered ranking quality after a neural embedding "
    "model in our small benchmark"
)


class SelectionItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    is_primary: bool = False
    confidence: float = 0.5
    reasoning: str = ""
    config: dict[str, Any] | None = None


class WhyNotReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    reason: str = ""


class SelectionReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    chunking: list[SelectionItem]
    retrieval: list[SelectionItem]
    reranking: list[SelectionItem]
    embedding: list[SelectionItem]
    why_not: list[WhyNotReply] = []


def allowed_names(vocab: Vocabulary, *, doc_type: str, budget: str) -> dict[Stage, list[str]]:
    """Per stage, the ids that are available here and not held back by the budget."""
    out: dict[Stage, list[str]] = {
        stage: [
            t.id
            for t in vocab.stage(stage)
            if t.available and budget_gate(stage, t.id, budget) is None
        ]
        for stage in STAGES
        if stage != "embedding"
    }
    inputs = Inputs(
        doc_type=doc_type,
        budget=budget,
        default_embedding=vocab.settings.default_embedding_model,
    )
    out["embedding"] = [model for model, _ in ranked_embeddings(inputs, vocab)]
    if out["embedding"]:
        out["reranking"] = _rerankers_after(out["embedding"][0], out["reranking"])
    return out


def _rerankers_after(embedder: str, rerankers: Sequence[str]) -> list[str]:
    """`rerankers` without the word-based ones when `embedder` ranks by meaning."""
    if not is_real_embedder(embedder):
        return list(rerankers)
    return [t for t in rerankers if t not in WORD_BASED_RERANKERS]


def _item(
    vocab: Vocabulary,
    stage: Stage,
    technique_id: str,
    *,
    confidence: float,
    reasoning: str,
    source: str,
    is_primary: bool = False,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    tech = vocab.get(stage, technique_id)
    scalars = {
        str(k)[:MAX_NAME_CHARS]: v[:MAX_NAME_CHARS] if isinstance(v, str) else v
        for k, v in list((config or {}).items())[:MAX_CONFIG_KEYS]
        if isinstance(v, str | int | bool) or (isinstance(v, float) and math.isfinite(v))
    }
    return {
        "id": technique_id,
        "label": tech.label if tech else technique_id,
        "is_primary": is_primary,
        "confidence": round(confidence, 3),
        "reasoning": reasoning[:MAX_REASON_CHARS],
        "config": scalars,
        "executes_as": tech.executes_as if tech else None,
        "source": source,
    }


def _why_unusable(vocab: Vocabulary, stage: Stage, technique_id: str, budget: str) -> str:
    tech = vocab.get(stage, technique_id)
    if tech is not None and not tech.available:
        return f"cannot run here: {tech.reason or tech.status}"
    held = budget_gate(stage, technique_id, budget)
    if held is None and stage == "reranking" and technique_id in WORD_BASED_RERANKERS:
        return WORD_BASED_REASON
    return held or f"over the {budget} budget"


def _find(vocab: Vocabulary, stage: Stage, name: str) -> Technique | None:
    """By id or alias, whatever the case: model ids carry capitals (`all-MiniLM-L6-v2`)."""
    wanted = name.strip()
    found = vocab.get(stage, wanted) or vocab.get(stage, wanted.lower())
    if found is not None:
        return found
    return next((t for t in vocab.stage(stage) if t.id.lower() == wanted.lower()), None)


def _accept(
    vocab: Vocabulary,
    stage: Stage,
    replies: Sequence[SelectionItem],
    allowed: Sequence[str],
    budget: str,
    rejected: list[dict[str, str]],
    adjustments: list[str],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for reply in replies:
        tech = _find(vocab, stage, reply.name)
        reason = None
        if tech is None:
            reason = "not a technique of this stage"
        elif tech.id not in allowed:
            reason = _why_unusable(vocab, stage, tech.id, budget)
        if reason is not None or tech is None:
            rejected.append(
                {"stage": stage, "name": reply.name[:MAX_NAME_CHARS], "reason": reason or ""}
            )
            continue
        if any(i["id"] == tech.id for i in items) or len(items) >= MAX_ITEMS_PER_STAGE:
            adjustments.append(f"{stage}: repeated or surplus entry {tech.id} removed")
            continue
        confidence = reply.confidence if math.isfinite(reply.confidence) else 0.5
        clamped = min(max(confidence, 0.0), 1.0)
        if clamped != reply.confidence:
            adjustments.append(f"{stage}: confidence of {tech.id} clamped to {clamped}")
        items.append(
            _item(
                vocab,
                stage,
                tech.id,
                confidence=clamped,
                reasoning=reply.reasoning,
                source="llm",
                is_primary=reply.is_primary,
                config=reply.config,
            )
        )
    return items


def _one_primary(stage: Stage, items: list[dict[str, Any]], adjustments: list[str]) -> None:
    flagged = [i for i in items if i["is_primary"]]
    chosen = max(flagged or items, key=lambda i: i["confidence"])
    if len(flagged) != 1:
        adjustments.append(
            f"{stage}: {len(flagged)} entries were marked primary; {chosen['id']} is the primary"
        )
    for i in items:
        i["is_primary"] = i is chosen
    items.sort(key=lambda i: not i["is_primary"])


def _llm_stage(
    vocab: Vocabulary,
    stage: Stage,
    replies: Sequence[SelectionItem],
    rules: engine.Recommendation,
    allowed: Sequence[str],
    budget: str,
    rejected: list[dict[str, str]],
    adjustments: list[str],
) -> list[dict[str, Any]]:
    result = rules.stages[stage]
    items = _accept(vocab, stage, replies, allowed, budget, rejected, adjustments)
    if stage == "embedding" and len(items) > 1:
        _one_primary(stage, items, adjustments)
        rejected.extend(
            {"stage": stage, "name": i["id"], "reason": "the embedding stage takes one entry"}
            for i in items[1:]
        )
        del items[1:]
    if not items:
        # An unusable embedding name keeps the model's confidence and reasoning (F-REC-09).
        asked = replies[0] if stage == "embedding" and replies else None
        confidence = FALLBACK_CONFIDENCE
        reasoning = " ".join(result.primary.reasons)
        if asked is not None and math.isfinite(asked.confidence):
            confidence = min(max(asked.confidence, 0.0), 1.0)
            reasoning = asked.reasoning or reasoning
        adjustments.append(f"{stage}: no usable entry; the rule choice {result.primary.id} is used")
        items = [
            _item(
                vocab,
                stage,
                result.primary.id,
                confidence=confidence,
                reasoning=reasoning,
                source="rules",
                is_primary=True,
            )
        ]
    _one_primary(stage, items, adjustments)
    if any(i["id"] == NONE_RERANKER for i in items[1:]):
        # "No reranker" beside a reranker would contradict it.
        items = [items[0], *(i for i in items[1:] if i["id"] != NONE_RERANKER)]
        adjustments.append(f"{stage}: {NONE_RERANKER} is only a primary; removed")

    wanted = 1 + MIN_AUGMENTATIONS[stage]
    candidates = [
        *(a.id for a in result.augmentations),
        result.primary.id,
        *(a["technique"] for a in rules.alternatives if a["stage"] == stage),
        *allowed,
    ]
    for technique_id in candidates:
        if len(items) >= wanted:
            break
        if technique_id not in allowed or technique_id == NONE_RERANKER:
            continue
        if any(i["id"] == technique_id for i in items):
            continue
        items.append(
            _item(
                vocab,
                stage,
                technique_id,
                confidence=FILL_CONFIDENCE,
                reasoning="Added by the rules to reach the minimum number of techniques.",
                source="rules",
            )
        )
        adjustments.append(f"{stage}: {technique_id} added to reach the minimum count")
    if len(items) < wanted:
        adjustments.append(f"{stage}: only {len(items)} of {wanted} techniques can run here")
    if items[0]["id"] == NONE_RERANKER:
        for extra in items[1:]:
            text = f"{evidence.OPTIONAL_REORDERING} {extra['reasoning']}"
            extra["reasoning"] = text[:MAX_REASON_CHARS]
    return items


def _rule_stage(
    vocab: Vocabulary, stage: Stage, rules: engine.Recommendation
) -> list[dict[str, Any]]:
    result = rules.stages[stage]
    return [
        _item(
            vocab,
            stage,
            choice.id,
            confidence=choice.confidence,
            reasoning=" ".join(choice.reasons),
            source="rules",
            is_primary=choice is result.primary,
            config=choice.params,
        )
        for choice in (result.primary, *result.augmentations)
    ]


def _why_not(
    vocab: Vocabulary,
    replies: Sequence[WhyNotReply],
    rules: engine.Recommendation,
    chosen: set[tuple[str, str]],
    rejected: list[dict[str, str]],
    adjustments: list[str],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen = set(chosen)
    for reply in replies:
        matches = [(s, t) for s in STAGES if (t := _find(vocab, s, reply.name)) is not None]
        if not matches:
            rejected.append(
                {
                    "stage": "why_not",
                    "name": reply.name[:MAX_NAME_CHARS],
                    "reason": "not a known technique",
                }
            )
            continue
        stage, tech = matches[0]
        if (stage, tech.id) in seen or len(out) >= MAX_WHY_NOT:
            continue
        seen.add((stage, tech.id))
        out.append(
            {
                "stage": stage,
                "technique": tech.id,
                "reason": reply.reason[:MAX_REASON_CHARS],
                "source": "llm",
            }
        )
    filled = 0
    for entry in rules.why_not:
        if len(out) >= MIN_WHY_NOT:
            break
        if (entry["stage"], entry["technique"]) in seen:
            continue
        seen.add((entry["stage"], entry["technique"]))
        out.append(
            {
                "stage": entry["stage"],
                "technique": entry["technique"],
                "reason": entry["reason"],
                "source": "rules",
            }
        )
        filled += 1
    if filled and replies:
        adjustments.append(f"why_not: {filled} entries added by the rules")
    return out


async def select_pipeline(
    llm: LLM | None,
    vocab: Vocabulary,
    *,
    profile: Mapping[str, Any],
    signals: Mapping[str, float],
    metrics: Mapping[str, Any] | None,
    doc_type: str,
    file_count: int,
    corpus_size: str,
    priority: str,
    budget: str,
    model: str | None = None,
    llm_error: str | None = None,
) -> dict[str, Any]:
    """Choose a pipeline. `llm` is None when no model can be built (`llm_error` says why)."""
    recommend = partial(
        engine.recommend,
        vocab,
        signals=signals,
        metrics=metrics,
        doc_type=doc_type,
        corpus_size=corpus_size,
        priority=priority,
        budget=budget,
    )
    rules = recommend()
    allowed = allowed_names(vocab, doc_type=doc_type, budget=budget)
    # Before the word-based ones are left out: which of them may run depends on the choice.
    rerankers = [
        t.id
        for t in vocab.stage("reranking")
        if t.available and budget_gate("reranking", t.id, budget) is None
    ]
    rejected: list[dict[str, str]] = []
    adjustments: list[str] = []
    reply: SelectionReply | None = None
    error = llm_error or "not_configured"
    used_model: str | None = None
    if llm is not None:
        empty = SelectionReply(chunking=[], retrieval=[], reranking=[], embedding=[])
        completion = await complete_json(
            llm,
            SelectionReply,
            build_select_messages(
                profile={k: v for k, v in profile.items() if k != "sample_queries"},
                signals={
                    k: v for k, v in signals.items() if k not in ("total_lines", "total_paragraphs")
                },
                corpus={
                    "files": file_count,
                    "words": int(signals.get("total_words", 0) or 0),
                    "corpus_size": corpus_size,
                    "priority": priority,
                    "budget": budget,
                },
                allowed=allowed,
            ),
            fallback=empty,
            task=LLMTask.SELECT_PIPELINE,
            model=model,
            temperature=SELECT_TEMPERATURE,
            max_tokens=SELECT_MAX_TOKENS,
        )
        if completion.source == "llm":
            reply = completion.value
            used_model = completion.results[-1].model
        else:
            error = public_error(completion.error) or "failed"
            logger.warning("llm pipeline selection failed", extra={"error": error})

    stages: dict[str, list[dict[str, Any]]] = {}
    why_not: list[dict[str, Any]] = []
    if reply is not None:

        def llm_stage(stage: Stage, of: engine.Recommendation) -> list[dict[str, Any]]:
            assert reply is not None
            return _llm_stage(
                vocab,
                stage,
                getattr(reply, stage),
                of,
                allowed[stage],
                budget,
                rejected,
                adjustments,
            )

        # The embedder first: what may rerank its results depends on it.
        embedding = llm_stage("embedding", rules)
        embedder = embedding[0]["id"]
        rules = recommend(reranking_for=embedder)
        allowed["reranking"] = _rerankers_after(embedder, rerankers)
        stages = {s: embedding if s == "embedding" else llm_stage(s, rules) for s in STAGES}
        if any(i["source"] == "llm" for items in stages.values() for i in items):
            chosen = {(stage, i["id"]) for stage, items in stages.items() for i in items}
            why_not = _why_not(vocab, reply.why_not, rules, chosen, rejected, adjustments)
        else:  # nothing of the reply was used, so the selection is not the model's
            reply, used_model, error = None, None, "no_usable_selection"
            rules, adjustments = recommend(), []
    if reply is None:
        stages = {stage: _rule_stage(vocab, stage, rules) for stage in STAGES}
        why_not = [
            {
                "stage": e["stage"],
                "technique": e["technique"],
                "reason": e["reason"],
                "source": "rules",
            }
            for e in rules.why_not[:MAX_WHY_NOT]
        ]

    confidences = [i["confidence"] for items in stages.values() for i in items]
    return {
        "source": "fallback" if reply is None else "llm",
        "error": error if reply is None else None,
        "provider": llm.provider if llm is not None else None,
        "model": used_model,
        "corpus_size": corpus_size,
        "priority": priority,
        "budget": budget,
        "stages": stages,
        "overall_confidence": round(sum(confidences) / len(confidences), 3),
        "why_not": why_not,
        "rejected": rejected,
        "adjustments": adjustments,
    }
