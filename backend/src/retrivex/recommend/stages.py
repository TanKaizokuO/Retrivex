"""The four stage functions (F-REC-01 .. F-REC-05, F-REC-08).

Both paths share these functions. The *profile* path (``Inputs.signals`` given) selects the primary
technique from the content signals; the *requirements* path (no signals) selects it from the stated
requirements (doc type, query type, priority, budget, GPU, metadata). Everything after the primary
is shared: a technique is only chosen when the vocabulary says it is `available`; a preferred
technique that cannot run is replaced by the next available one and the substitution is recorded
(`fallback_from`, a skipped entry and a note). Techniques whose rule fired but cannot run are listed
in `skipped` with the reason. Every evaluated rule leaves a note (with the signal values) that
`why_not` turns into the why-not entry.

Pure: no FastAPI or database imports.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from retrivex.analysis.decision import FORMULA_NOTE, FORMULA_NOTE_THRESHOLD, decide_chunking
from retrivex.chunking.base import DEFAULT_CHUNK_SIZE, DEFAULT_OVERLAP
from retrivex.providers.embeddings.recommend import rank, tags_for
from retrivex.recommend import confidence as conf
from retrivex.recommend import evidence
from retrivex.recommend.modifiers import apply_modifiers
from retrivex.recommend.vocabulary import NONE_RERANKER, Stage, Technique, Vocabulary

MAX_RETRIEVAL_AUGMENTATIONS = 8
LARGE_CORPUS_WORDS = 50_000
HUGE_CORPUS_WORDS = 500_000
REGULATED = ("legal", "medical", "financial")

# Retrieval techniques that call an LLM per query: gated when the budget is `free`.
LLM_RETRIEVAL = frozenset(
    {"hyde", "multi_query", "query_expansion", "sub_query", "step_back", "adaptive", "corrective"}
)
# Contextual retrieval costs money on every document.
NEEDS_BUDGET_FOR_CONTEXT = ("free", "low")

PRIMARY_STRENGTH: dict[str, float] = {
    "semantic": 0.7,
    "hybrid": 0.85,
    "cascade": 0.85,
    "cross_encoder": 0.85,
    "flashrank": 0.8,
    "bge": 0.75,
}
DEFAULT_STRENGTH = 0.6

REQUIREMENTS_CHUNKING: dict[str, tuple[int, int]] = {
    "recursive": (512, 50),
    "contextual": (512, 50),
    "semantic": (512, 80),
    "code_aware": (400, 0),
    "heading_based": (600, 75),
}


@dataclass(frozen=True)
class Inputs:
    """What every stage reads. ``signals`` is None on the requirements path."""

    doc_type: str = "general"
    corpus_size: str = "medium"
    priority: str = "accuracy"
    budget: str = "moderate"
    signals: Mapping[str, float] | None = None
    has_gpu: bool = False
    has_metadata: bool = False
    query_type: str = "factoid"
    default_embedding: str = "retrivex-hash-384"
    metrics: Mapping[str, Any] | None = None  # document-profile values for F-SUG-04
    # The embedding stage's pick, which the reranking stage depends on. The default keeps callers
    # of one stage on the rules for the offline hash embedder.
    real_embedder: bool = False
    embedder: str | None = None

    @property
    def mode(self) -> str:
        return "profile" if self.signals is not None else "requirements"

    def sig(self, key: str) -> float:
        return float((self.signals or {}).get(key, 0) or 0)

    def pick(self, *keys: str) -> dict[str, float]:
        return {k: round(self.sig(k), 4) for k in keys}


@dataclass
class Choice:
    id: str
    label: str
    strength: float
    confidence: float
    rule_id: str
    reasons: list[str]
    signals: dict[str, float] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    executes_as: str | None = None
    fallback_from: str | None = None
    cost_note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "strength": self.strength,
            "confidence": self.confidence,
            "rule_id": self.rule_id,
            "reasons": list(self.reasons),
            "signals": dict(self.signals),
            "params": dict(self.params),
            "executes_as": self.executes_as,
            "fallback_from": self.fallback_from,
            "cost_note": self.cost_note,
        }


@dataclass
class Skipped:
    """A technique whose rule fired but that was not added."""

    id: str
    strength: float
    status: str  # unavailable | gated | not_supported
    reason: str
    signals: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "strength": self.strength,
            "status": self.status,
            "reason": self.reason,
            "signals": dict(self.signals),
        }


@dataclass
class Note:
    """Why a technique was not chosen, with the signal values behind the decision."""

    reason: str
    # not_selected | unavailable | gated | not_evaluated | not_supported
    status: str = "not_selected"
    signals: dict[str, float] = field(default_factory=dict)


@dataclass
class StageResult:
    stage: Stage
    primary: Choice
    augmentations: list[Choice] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    notes: dict[str, Note] = field(default_factory=dict)
    rule_signals: dict[str, float] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def chosen_ids(self) -> list[str]:
        return [self.primary.id, *(a.id for a in self.augmentations)]

    def as_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "primary": self.primary.as_dict(),
            "augmentations": [a.as_dict() for a in self.augmentations],
            "skipped": [s.as_dict() for s in self.skipped],
            "decision": None,
            "warnings": [],
            "ranking": None,
            **self.extra,
        }


def budget_gate(stage: Stage, tid: str, budget: str) -> str | None:
    """A reason this technique is held back by the budget, or None."""
    if stage == "retrieval" and tid in LLM_RETRIEVAL and budget == "free":
        return f"{tid} calls an LLM on every query and the budget is free"
    if (
        stage == "retrieval"
        and tid == "contextual_retrieval"
        and budget in NEEDS_BUDGET_FOR_CONTEXT
    ):
        return (
            "contextual retrieval adds a generated context per chunk "
            f"(about 2 to 9 USD per million document tokens) and the budget is {budget}"
        )
    if stage == "reranking" and tid in ("llm_listwise", "llm_pointwise") and budget == "free":
        return f"{tid} calls an LLM per query and the budget is free"
    return None


def _label(tech: Technique | None, fallback: str) -> str:
    return tech.label if tech is not None else fallback


def _g(value: float) -> str:
    return f"{value:g}"


class _Resolver:
    """Shared by the four stages: availability, gating, fallback and augmentation bookkeeping."""

    def __init__(self, stage: Stage, inputs: Inputs, vocab: Vocabulary) -> None:
        self.stage: Stage = stage
        self.inputs = inputs
        self.vocab = vocab
        self.notes: dict[str, Note] = {}
        self.skipped: list[Skipped] = []
        self.augmentations: list[Choice] = []

    def note(self, tid: str, reason: str, status: str = "not_selected", **signals: float) -> None:
        canonical = self.canonical(tid)
        self.notes[canonical] = Note(reason, status, {k: round(v, 4) for k, v in signals.items()})

    def canonical(self, tid: str) -> str:
        tech = self.vocab.get(self.stage, tid)
        return tech.id if tech is not None else tid

    def usable(self, tid: str) -> tuple[Technique | None, str | None]:
        """(technique, why it cannot be used). ``None`` reason means usable."""
        tech = self.vocab.get(self.stage, tid)
        if tech is None:
            return None, f"{tid} is not in the vocabulary"
        if not tech.available:
            return tech, tech.reason or f"{tech.id} is {tech.status}"
        held = budget_gate(self.stage, tech.id, self.inputs.budget)
        if held is not None:
            return tech, held
        return tech, None

    def first_usable(self, preferences: list[str]) -> tuple[Technique, str | None]:
        """The first usable preference. Returns (technique, preferred id when it was replaced)."""
        first = self.canonical(preferences[0])
        for tid in preferences:
            tech, problem = self.usable(tid)
            if problem is None and tech is not None:
                return tech, (first if tech.id != first else None)
            if tech is not None:
                status = "gated" if tech.available else "unavailable"
                self.note(tech.id, f"{tech.id} cannot be used here: {problem}", status)
        raise LookupError(f"no usable {self.stage} technique among {preferences}")

    def consider(
        self,
        tid: str,
        strength: float,
        fired: bool,
        *,
        confidence: float,
        why_yes: str,
        why_no: str,
        signals: dict[str, float],
        params: dict[str, Any] | None = None,
        rule_id: str | None = None,
        cost_note: str | None = None,
    ) -> None:
        tech = self.vocab.get(self.stage, tid)
        canonical = tech.id if tech is not None else tid
        if not fired:
            self.note(canonical, why_no, "not_selected", **signals)
            return
        tech, problem = self.usable(canonical)
        if problem is not None:
            status = "gated" if tech is not None and tech.available else "unavailable"
            reason = f"{canonical}: the rule matched ({why_yes}) but {problem}"
            self.skipped.append(Skipped(canonical, strength, status, reason, dict(signals)))
            self.note(canonical, reason, status, **signals)
            return
        self.augmentations.append(
            Choice(
                id=canonical,
                label=_label(tech, canonical),
                strength=strength,
                confidence=confidence,
                rule_id=rule_id or canonical,
                reasons=[why_yes],
                signals=dict(signals),
                params=params or {},
                executes_as=tech.executes_as if tech is not None else None,
                cost_note=cost_note,
            )
        )

    def not_evaluated(self, tid: str, needs: str) -> None:
        self.note(
            tid,
            f"{tid} is decided from {needs}; there are no content signals on the requirements path",
            "not_evaluated",
        )

    def finish_augmentations(self, limit: int | None = None) -> list[Choice]:
        ordered = sorted(self.augmentations, key=lambda c: (-c.strength, c.id))
        if limit is not None and len(ordered) > limit:
            for dropped in ordered[limit:]:
                self.note(dropped.id, f"{dropped.id} matched but the stage allows {limit}")
            ordered = ordered[:limit]
        return ordered


def _primary(
    r: _Resolver,
    tech: Technique,
    fallback_from: str | None,
    *,
    rule_id: str,
    confidence: float,
    strength: float | None,
    reasons: list[str],
    signals: dict[str, float],
    params: dict[str, Any],
    cost_note: str | None = None,
) -> Choice:
    if fallback_from is not None:
        confidence = min(confidence, conf.CONFIDENCE_FALLBACK_CAP)
        problem = r.notes.get(fallback_from)
        reasons = [
            *reasons,
            f"{fallback_from} was preferred but could not be used"
            + (f" ({problem.reason})" if problem else "")
            + f"; {tech.id} is the next available choice.",
        ]
    return Choice(
        id=tech.id,
        label=tech.label,
        strength=strength
        if strength is not None
        else PRIMARY_STRENGTH.get(tech.id, DEFAULT_STRENGTH),
        confidence=round(confidence, 2),
        rule_id=rule_id,
        reasons=reasons,
        signals=signals,
        params=params,
        executes_as=tech.executes_as,
        fallback_from=fallback_from,
        cost_note=cost_note,
    )


# -- chunking (F-REC-01, F-REC-02, F-REC-08) -------------------------------------------------------

_CHUNK_RULE_SIGNALS: dict[str, tuple[str, ...]] = {
    "code_heavy": ("code_ratio",),
    "hierarchical_headings": ("heading_depth", "avg_paragraph_sentences"),
    "headings": ("heading_density", "avg_paragraph_sentences"),
    "questions": ("question_density",),
    "long_sentences": ("avg_sentence_length",),
    "short_text": ("avg_paragraph_sentences", "avg_sentence_length"),
    "tables": ("table_ratio",),
    "insufficient_text": ("total_words",),
    "support_qa": (),
    "default": (
        "code_ratio",
        "heading_density",
        "question_density",
        "avg_sentence_length",
        "table_ratio",
    ),
}


def _requirements_chunking(inputs: Inputs) -> tuple[str, str, str]:
    """(method, rule id, reason) from F-REC-08. A document type outside the list is general."""
    if inputs.priority == "speed":
        return (
            "recursive",
            "req_speed",
            "Speed is the priority, so fast recursive splitting is used.",
        )
    if inputs.budget == "unlimited" and inputs.priority == "accuracy":
        return (
            "contextual",
            "req_unlimited_accuracy",
            "Accuracy with an unlimited budget, so each chunk gets a generated context.",
        )
    if inputs.doc_type in REGULATED:
        return (
            "semantic",
            "req_regulated",
            f"{inputs.doc_type.capitalize()} text keeps meaning across sentences, so chunks "
            "split where the meaning shifts.",
        )
    if inputs.doc_type == "code":
        return "code_aware", "req_code", "Code is split along definitions."
    if inputs.doc_type == "academic":
        return "heading_based", "req_academic", "Academic papers are split along their headings."
    return (
        "recursive",
        "req_default",
        "No requirement calls for more, so recursive splitting is used.",
    )


def _suggestion(inputs: Inputs, rule_id: str) -> tuple[dict[str, float], str, float | None]:
    """(signals, what the text cites, confidence) of a chunking rule or modifier. A rule of the
    decision function has its own confidence there (None here)."""
    if rule_id == "support_qa":
        return {}, f"document type {inputs.doc_type}", None
    if rule_id == "modifier_complex_structure":
        return {"has_complex_structure": 1.0}, "has_complex_structure true", conf.from_margin(0.0)
    if rule_id == "modifier_repetition":
        score = float((inputs.metrics or {})["repetition_score"])
        return (
            {"repetition_score": round(score, 4)},
            f"repetition_score {_g(score)}",
            conf.signal_confidence(score, 0.3),
        )
    key = {
        "hierarchical_headings": "heading_depth",
        "headings": "heading_density",
        "questions": "question_density",
        "long_sentences": "avg_sentence_length",
        "short_text": "avg_sentence_length",
    }.get(rule_id, "total_words")
    return (
        inputs.pick(*_CHUNK_RULE_SIGNALS.get(rule_id, (key,))),
        f"{key} {_g(inputs.sig(key))}",
        None,
    )


def _skip_unsupported_chunkers(
    r: _Resolver, inputs: Inputs, decision: Mapping[str, Any], picked: str
) -> None:
    """Record what another rule or modifier would have chosen, and why it is not the pick."""
    changed = apply_modifiers(
        decision["method"], decision["chunk_size"], decision["overlap"], inputs.metrics
    )
    suggestions = [(str(decision["method"]), str(decision["rule_id"]))]
    if changed.method_rule is not None:
        suggestions.append((changed.method, changed.method_rule))
    for method, rule_id in suggestions:
        if method == picked or any(s.id == method for s in r.skipped):
            continue
        signals, cited, own = _suggestion(inputs, rule_id)
        confidence = float(decision["confidence"]) if own is None else own
        reason = evidence.unsupported_chunker(method, rule_id, cited)
        r.skipped.append(
            Skipped(method, round(confidence, 2), "not_supported", reason, dict(signals))
        )
        r.note(method, reason, "not_supported", **signals)


def _unapplied_sizes(
    inputs: Inputs, decision: Mapping[str, Any], method: str, size: int, overlap: int
) -> list[str]:
    """What a rule or a modifier would only have changed in the size of the picked `method`.
    Nothing else records it: the pick's own method cannot be listed as skipped."""
    changed = apply_modifiers(
        decision["method"], decision["chunk_size"], decision["overlap"], inputs.metrics
    )
    rule = (decision["method"], decision["chunk_size"], decision["overlap"])
    suggested = {f"the {decision['rule_id']} rule": rule}
    if (changed.method, changed.chunk_size, changed.overlap) != rule:
        suggested["the size modifiers"] = (changed.method, changed.chunk_size, changed.overlap)
    return [
        f"A size of {size}/{overlap} is kept: {source} would have used {other}/{other_overlap}, "
        "which is not applied because it has not been shown to beat the default."
        for source, (theirs, other, other_overlap) in suggested.items()
        if theirs == method and (other, other_overlap) != (size, overlap)
    ]


def select_chunking(inputs: Inputs, vocab: Vocabulary) -> StageResult:
    """With content signals the pick is recursive 512/50, or code_aware 400/0 for code-heavy
    content (R4). The decision function still runs: it is stored as `decision`, and what it or a
    modifier would have chosen is listed as skipped."""
    r = _Resolver("chunking", inputs, vocab)
    detail: dict[str, Any] | None = None
    if inputs.signals is not None:
        detail = decide_chunking(
            inputs.signals, doc_type=inputs.doc_type, corpus_size=inputs.corpus_size
        ).as_dict()
        rule_id = detail["rule_id"]
        if rule_id in ("code_heavy", "insufficient_text"):
            method, size, overlap = detail["method"], detail["chunk_size"], detail["overlap"]
            confidence = detail["confidence"]
            reasons = list(detail["reasons"])
        else:
            method, rule_id = "recursive", "default"
            size, overlap = DEFAULT_CHUNK_SIZE, DEFAULT_OVERLAP
            confidence = conf.CONFIDENCE_DEFAULT
            reasons = [evidence.DEFAULT_CHUNKING_REASON]
            if inputs.sig("formula_ratio") > FORMULA_NOTE_THRESHOLD:
                reasons.append(FORMULA_NOTE)
        if rule_id == "default":
            reasons += _unapplied_sizes(inputs, detail, method, size, overlap)
        rule_signals = inputs.pick(*_CHUNK_RULE_SIGNALS.get(rule_id, ()))
        _skip_unsupported_chunkers(r, inputs, detail, method)
    else:
        method, rule_id, reason = _requirements_chunking(inputs)
        size, overlap = REQUIREMENTS_CHUNKING[method]
        confidence = (
            conf.CONFIDENCE_DEFAULT if rule_id == "req_default" else conf.CONFIDENCE_REQUIREMENT
        )
        reasons, rule_signals = [reason], {}
    tech, fallback = r.first_usable(list(dict.fromkeys([method, "recursive"])))
    if fallback is not None:
        method, size, overlap = tech.id, DEFAULT_CHUNK_SIZE, DEFAULT_OVERLAP
    params: dict[str, Any] = {"method": method, "chunk_size": size, "overlap": overlap}
    if method == "contextual":
        params["base_method"] = "recursive"
    primary = _primary(
        r,
        tech,
        fallback,
        rule_id=rule_id,
        confidence=confidence,
        strength=round(float(confidence), 2) if inputs.signals is not None else 0.8,
        reasons=reasons,
        signals=rule_signals,
        params=params,
    )

    if inputs.signals is not None:
        depth = inputs.sig("heading_depth")
        s1 = inputs.pick("heading_depth")
        r.consider(
            "parent_child", 0.75, depth >= 2,
            confidence=conf.signal_confidence(depth, 2),
            why_yes=f"heading_depth {_g(depth)} is at least 2, so sections have parents to return",
            why_no=f"heading_depth {_g(depth)} is below 2, so there is no section hierarchy",
            signals=s1, params={"retrieval": "parent_document"},
        )  # fmt: skip
        xref, ner = inputs.sig("cross_ref_ratio"), inputs.sig("named_entity_density")
        s2 = inputs.pick("cross_ref_ratio", "named_entity_density")
        best = max(conf.margin(xref, 0.02), conf.margin(ner, 0.03))
        r.consider(
            "summary_augmented", 0.65, xref > 0.02 or ner > 0.03,
            confidence=conf.from_margin(best),
            why_yes=f"cross_ref_ratio {_g(xref)} (> 0.02) or named_entity_density {_g(ner)} "
            "(> 0.03): chunks lean on their surroundings",
            why_no=f"cross_ref_ratio {_g(xref)} is not above 0.02 and named_entity_density "
            f"{_g(ner)} is not above 0.03",
            signals=s2, params={"method": "contextual", "base_method": method},
        )  # fmt: skip
        formula = inputs.sig("formula_ratio")
        r.consider(
            "formula_preserving", 0.7, formula > 0.01,
            confidence=conf.signal_confidence(formula, 0.01),
            why_yes=f"formula_ratio {_g(formula)} is above 0.01",
            why_no=f"formula_ratio {_g(formula)} is not above 0.01",
            signals=inputs.pick("formula_ratio"),
        )  # fmt: skip
    else:
        for tid in ("parent_child", "summary_augmented", "formula_preserving"):
            r.not_evaluated(tid, "heading depth, cross references and formula density")
    return StageResult(
        "chunking",
        primary,
        r.finish_augmentations(),
        r.skipped,
        r.notes,
        rule_signals,
        extra={"decision": detail, "warnings": []},
    )


# -- retrieval (F-REC-03, F-REC-08) ----------------------------------------------------------------

RETRIEVAL_FALLBACKS: dict[str, list[str]] = {
    "sub_query": ["multi_query", "hybrid"],
    "multi_query": ["hybrid"],
    "adaptive": ["hybrid"],
    "document_summary": ["hybrid"],
    "corrective": ["hybrid"],
    "metadata_filter": ["hybrid"],
}


def _requirements_retrieval(inputs: Inputs) -> tuple[str, str, str]:
    q, size = inputs.query_type, inputs.corpus_size
    if inputs.priority == "speed":
        return "semantic", "req_speed", "Speed is the priority, so plain dense search is used."
    if inputs.priority == "cost" and inputs.budget == "free":
        return (
            "hybrid",
            "req_cost_free",
            "Cost priority on a free budget: hybrid search needs no LLM.",
        )
    if q == "multi-hop":
        return "sub_query", "req_multi_hop", "Multi-hop questions are split into sub-questions."
    if q == "analytical":
        return (
            "multi_query",
            "req_analytical",
            "Analytical questions are searched with several rewrites.",
        )
    if q == "conversational":
        return (
            "adaptive",
            "req_conversational",
            "Conversational questions need an adaptive strategy.",
        )
    if size == "large" and inputs.has_metadata:
        return (
            "metadata_filter",
            "req_large_metadata",
            "A large corpus with metadata is filtered first.",
        )
    if size == "large":
        return (
            "document_summary",
            "req_large",
            "A large corpus is searched by document summary first.",
        )
    if inputs.budget == "unlimited":
        return "corrective", "req_unlimited", "An unlimited budget allows corrective retrieval."
    return "hybrid", "req_default", "Hybrid search is the safe default."


def select_retrieval(inputs: Inputs, vocab: Vocabulary) -> StageResult:
    r = _Resolver("retrieval", inputs, vocab)
    if inputs.signals is not None:
        div = inputs.sig("vocabulary_diversity")
        wanted, rule_id, confidence = "hybrid", "default_hybrid", conf.CONFIDENCE_DEFAULT
        why = (
            f"Corpus is {inputs.corpus_size} and vocabulary_diversity is {_g(div)}; dense plus "
            "keyword search is used for every set of content signals."
        )
        signals = inputs.pick("vocabulary_diversity")
        r.note(
            "semantic",
            evidence.semantic_not_picked(inputs.corpus_size, div),
            vocabulary_diversity=div,
        )
    else:
        wanted, rule_id, why = _requirements_retrieval(inputs)
        confidence = (
            conf.CONFIDENCE_DEFAULT if rule_id == "req_default" else conf.CONFIDENCE_REQUIREMENT
        )
        signals = {}
    chain = [wanted, *RETRIEVAL_FALLBACKS.get(wanted, []), "hybrid"]
    tech, fallback = r.first_usable(list(dict.fromkeys(chain)))
    params: dict[str, Any] = {"strategy": tech.id}
    primary = _primary(
        r, tech, fallback, rule_id=rule_id, confidence=confidence, strength=None,
        reasons=[why], signals=signals, params=params,
    )  # fmt: skip

    size = inputs.corpus_size
    if inputs.signals is not None:
        formula, table = inputs.sig("formula_ratio"), inputs.sig("table_ratio")
        r.consider(
            "bm25_boost", 0.7, formula > 0.01 or table > 0.1,
            confidence=conf.from_margin(max(conf.margin(formula, 0.01), conf.margin(table, 0.1))),
            why_yes=f"formula_ratio {_g(formula)} (> 0.01) or table_ratio {_g(table)} (> 0.1): "
            "exact terms and numbers matter",
            why_no=f"formula_ratio {_g(formula)} is not above 0.01 and table_ratio {_g(table)} "
            "is not above 0.1",
            signals=inputs.pick("formula_ratio", "table_ratio"), params={"alpha": 0.5},
        )  # fmt: skip
        comp = inputs.sig("comparison_patterns")
        r.consider(
            "sub_query", 0.75, comp > 0.02,
            confidence=conf.signal_confidence(comp, 0.02),
            why_yes=f"comparison_patterns {_g(comp)} is above 0.02: questions compare things",
            why_no=f"comparison_patterns {_g(comp)} is not above 0.02",
            signals=inputs.pick("comparison_patterns"),
        )  # fmt: skip
        asl = inputs.sig("avg_sentence_length")
        academic = inputs.doc_type in ("academic",)
        r.consider(
            "hyde", 0.7, academic and asl > 20,
            confidence=conf.signal_confidence(asl, 20),
            why_yes=f"{inputs.doc_type} text with avg_sentence_length {_g(asl)} (> 20): "
            "a hypothetical answer matches its register",
            why_no=f"document type is {inputs.doc_type} (needs academic) and avg_sentence_length "
            f"is {_g(asl)} (needs > 20)",
            signals=inputs.pick("avg_sentence_length"),
        )  # fmt: skip
        xref, ner = inputs.sig("cross_ref_ratio"), inputs.sig("named_entity_density")
        r.consider(
            "graph_rag", 0.6, xref > 0.05 and ner > 0.03,
            confidence=conf.from_margin(min(conf.margin(xref, 0.05), conf.margin(ner, 0.03))),
            why_yes=f"cross_ref_ratio {_g(xref)} (> 0.05) and named_entity_density "
            f"{_g(ner)} (> 0.03)",
            why_no=f"cross_ref_ratio {_g(xref)} must exceed 0.05 and named_entity_density "
            f"{_g(ner)} must exceed 0.03",
            signals=inputs.pick("cross_ref_ratio", "named_entity_density"),
        )  # fmt: skip
        r.consider(
            "multi_hop", 0.65, xref > 0.02,
            confidence=conf.signal_confidence(xref, 0.02),
            why_yes=f"cross_ref_ratio {_g(xref)} is above 0.02: answers span linked passages",
            why_no=f"cross_ref_ratio {_g(xref)} is not above 0.02",
            signals=inputs.pick("cross_ref_ratio"),
        )  # fmt: skip
        depth = inputs.sig("heading_depth")
        r.consider(
            "metadata_filter", 0.7, depth >= 2,
            confidence=conf.signal_confidence(depth, 2),
            why_yes=f"heading_depth {_g(depth)} is at least 2: section metadata narrows the search",
            why_no=f"heading_depth {_g(depth)} is below 2",
            signals=inputs.pick("heading_depth"),
        )  # fmt: skip
        words = inputs.sig("total_words")
        multi_scale_fired = size in ("medium", "large") or words > LARGE_CORPUS_WORDS
        multi_why = f"corpus is {size} with {_g(words)} words"
    else:
        for tid in ("bm25_boost", "hyde", "graph_rag", "multi_hop"):
            r.not_evaluated(tid, "content signals (formulas, tables, sentence length, links)")
        q = inputs.query_type
        r.consider(
            "sub_query", 0.75, q == "multi-hop" and inputs.priority != "speed",
            confidence=conf.CONFIDENCE_REQUIREMENT,
            why_yes="the questions are multi-hop",
            why_no=f"needs multi-hop questions without speed priority; query type is {q}, "
            f"priority is {inputs.priority}",
            signals={},
        )  # fmt: skip
        r.consider(
            "metadata_filter", 0.7, inputs.has_metadata,
            confidence=conf.CONFIDENCE_REQUIREMENT,
            why_yes="the documents have metadata to filter on",
            why_no="has_metadata is false", signals={},
        )  # fmt: skip
        multi_scale_fired = size in ("medium", "large")
        multi_why = f"corpus is {size}"
    r.consider(
        "document_summary", 0.75, size == "large",
        confidence=conf.CONFIDENCE_REQUIREMENT,
        why_yes="the corpus is large, so documents are found by summary first",
        why_no=f"corpus is {size}, not large", signals={},
    )  # fmt: skip
    r.consider(
        "contextual_retrieval", 0.8, size in ("medium", "large"),
        confidence=conf.CONFIDENCE_REQUIREMENT,
        why_yes=f"corpus is {size}, so chunks gain from a context",
        why_no=f"corpus is {size}; contextual retrieval is for medium and large corpora",
        signals={}, cost_note="about 2 to 9 USD per million document tokens with an LLM context, "
        "more for longer documents; the offline context is free",
        params={"method": "contextual"},
    )  # fmt: skip
    r.consider(
        "multi_scale_indexing", 0.7, multi_scale_fired,
        confidence=conf.CONFIDENCE_REQUIREMENT,
        why_yes=f"{multi_why}: chunk sizes 128, 512 and 1024 fused with RRF",
        why_no=f"corpus is {size}; multi-scale indexing is for medium and large corpora",
        signals={}, params={"chunk_sizes": [128, 512, 1024], "fusion": "rrf"},
    )  # fmt: skip
    augmentations = [
        a for a in r.finish_augmentations(MAX_RETRIEVAL_AUGMENTATIONS) if a.id != primary.id
    ]
    return StageResult("retrieval", primary, augmentations, r.skipped, r.notes, signals)


# -- reranking (F-REC-04, F-REC-08) ----------------------------------------------------------------

RERANK_FALLBACKS: dict[str, list[str]] = {
    "cross_encoder": ["bge", "flashrank"],
    "bge": ["cross_encoder", "flashrank"],
    "llm_listwise": ["cascade", "flashrank"],
    "cascade": ["flashrank"],
}


def _requirements_reranking(inputs: Inputs) -> tuple[str, str, str]:
    if inputs.priority == "speed":
        return "flashrank", "req_speed", "Speed is the priority, so the fast reranker is used."
    if inputs.budget == "free":
        pick = "bge" if inputs.has_gpu else "cross_encoder"
        return pick, "req_free", f"A free budget uses a local model ({pick})."
    if inputs.budget == "unlimited" and inputs.priority == "accuracy":
        return (
            "llm_listwise",
            "req_unlimited_accuracy",
            "An unlimited budget allows LLM listwise reranking.",
        )
    if inputs.corpus_size == "large":
        return "cascade", "req_large", "A large corpus is reranked in cascade stages."
    return "cross_encoder", "req_default", "A cross-encoder is the accurate default."


def _cascade_params(r: _Resolver) -> tuple[dict[str, Any], str | None]:
    """The cascade stages: a fast first pass, then the best second stage that can run."""
    _, problem = r.usable("cross_encoder")
    if problem is None:
        stages = [{"method": "flashrank", "keep": 20}, {"method": "cross_encoder", "keep": 5}]
        return {"stages": stages}, None
    _, llm_problem = r.usable("llm_pointwise")
    if r.inputs.budget == "free":
        return {}, (
            f"cascade needs a second stage: cross_encoder ({problem}) and llm_pointwise "
            "would spend on every query while the budget is free"
        )
    if llm_problem is not None:
        return {}, f"cascade has no usable second stage ({llm_problem})"
    stages = [{"method": "flashrank", "keep": 20}, {"method": "llm_pointwise", "keep": 5}]
    return {"stages": stages, "note": f"cross_encoder is not usable ({problem})"}, None


def _no_reranker(r: _Resolver, inputs: Inputs) -> tuple[Choice, dict[str, float]]:
    """After a neural embedding model no reranker is picked, whatever the priority or budget."""
    signals = inputs.pick("total_words") if inputs.signals is not None else {}
    for tid, why_not in evidence.NOT_PICKED_AFTER_NEURAL.items():
        tech = r.vocab.get("reranking", tid)
        if tech is None:
            continue
        if tech.available:
            r.note(tid, why_not, "not_selected", **signals)
        else:
            reason = f"{tid} cannot run here: {tech.reason or tech.status}. {why_not}"
            r.note(tid, reason, "unavailable", **signals)
    tech, _ = r.first_usable([NONE_RERANKER])
    primary = _primary(
        r,
        tech,
        None,
        rule_id="no_rerank_real_embedder",
        confidence=conf.CONFIDENCE_DEFAULT,
        strength=None,
        reasons=[evidence.no_reranker_reason(inputs.embedder or "the embedding model")],
        signals=signals,
        params={"method": NONE_RERANKER},
    )
    return primary, signals


def _reranker(r: _Resolver, inputs: Inputs) -> tuple[Choice, dict[str, float]]:
    """The reranker after the offline hash embedder (F-REC-04, F-REC-08)."""
    if inputs.signals is not None:
        words = inputs.sig("total_words")
        signals = inputs.pick("total_words")
        if inputs.priority != "speed" and words > LARGE_CORPUS_WORDS:
            wanted, rule_id = "cascade", "large_cascade"
            confidence = conf.signal_confidence(words, LARGE_CORPUS_WORDS)
            why = f"total_words {_g(words)} (> 50000) with {inputs.priority} priority: a cascade."
        else:
            wanted = {"accuracy": "cross_encoder", "speed": "flashrank"}.get(inputs.priority, "bge")
            rule_id = f"priority_{inputs.priority}"
            confidence = conf.CONFIDENCE_REQUIREMENT
            why = f"Priority is {inputs.priority}, so {wanted} is used."
    else:
        wanted, rule_id, why = _requirements_reranking(inputs)
        confidence = (
            conf.CONFIDENCE_DEFAULT if rule_id == "req_default" else conf.CONFIDENCE_REQUIREMENT
        )
        signals = {}
    chain = list(dict.fromkeys([wanted, *RERANK_FALLBACKS.get(wanted, []), "flashrank"]))
    stages: list[dict[str, Any]] = []
    stage_note: str | None = None
    if "cascade" in chain:
        cascade_params, blocked = _cascade_params(r)
        if blocked is not None:
            r.note("cascade", blocked, "gated")
            chain.remove("cascade")
        else:
            stages = cascade_params["stages"]
            stage_note = cascade_params.get("note")
    tech, fallback = r.first_usable(chain)
    if wanted == "cascade" and tech.id != "cascade":
        fallback = "cascade"
    params: dict[str, Any] = {"method": tech.id}
    if tech.id == "cascade":
        # Only keys the rerank registry accepts: the note goes into the reasons.
        params["parameters"] = {"stages": stages}
    primary = _primary(
        r,
        tech,
        fallback,
        rule_id=rule_id,
        confidence=confidence,
        strength=None,
        reasons=[why],
        signals=signals,
        params=params,
    )
    if tech.id == "cascade":
        primary.reasons.append("Stages: " + " then ".join(x["method"] for x in stages) + ".")
        if stage_note is not None:
            primary.reasons.append(f"{stage_note}.")
        for x in stages:
            reason = f"{x['method']} runs as a stage of the cascade"
            r.note(x["method"], reason, "not_selected", **signals)
    return primary, signals


def select_reranking(inputs: Inputs, vocab: Vocabulary) -> StageResult:
    r = _Resolver("reranking", inputs, vocab)
    primary, signals = (_no_reranker if inputs.real_embedder else _reranker)(r, inputs)

    if inputs.signals is not None:
        hd = inputs.sig("heading_density")
        r.consider(
            "diversity", 0.7, hd > 0.02,
            confidence=conf.signal_confidence(hd, 0.02),
            why_yes=f"heading_density {_g(hd)} is above 0.02: many sections, so results are "
            "diversified",
            why_no=f"heading_density {_g(hd)} is not above 0.02",
            signals=inputs.pick("heading_density"), rule_id="mmr_diversity",
        )  # fmt: skip
    else:
        r.not_evaluated("diversity", "heading density")
    r.consider(
        "lost_in_middle", 0.9, True,
        confidence=conf.CONFIDENCE_REQUIREMENT,
        why_yes="always applied: the strongest results go to the start and end of the context",
        why_no="", signals={},
    )  # fmt: skip
    augmentations = [a for a in r.finish_augmentations() if a.id != primary.id]
    if primary.id == NONE_RERANKER:  # or the text would ask for a rerank step it just ruled out
        for extra in augmentations:
            extra.reasons = [evidence.OPTIONAL_REORDERING, *extra.reasons]
    return StageResult("reranking", primary, augmentations, r.skipped, r.notes, signals)


# -- embedding (F-REC-05, F-REC-08) ----------------------------------------------------------------


def _budget_ok(budget: str, entry: Mapping[str, Any]) -> bool:
    price = entry.get("cost_per_million_tokens")
    if budget == "free":
        return price in (None, 0, 0.0)
    if budget == "low":
        return price is None or float(price) <= 0.02
    return True


def ranked_embeddings(inputs: Inputs, vocab: Vocabulary) -> list[tuple[str, tuple[str, ...]]]:
    """Available models that fit the budget, best first: the configured default, then the
    catalogue ranking for the document type. Returns (id, matched tags)."""
    entries = [
        t.extra["catalogue"]
        for t in vocab.stage("embedding")
        if t.available and t.extra.get("catalogue")
    ]
    entries = [e for e in entries if _budget_ok(inputs.budget, e)]
    tags, _ = tags_for(inputs.doc_type)
    ranked = [(s.entry["id"], s.matched) for s in rank(entries, tags)]
    default = inputs.default_embedding
    ranked.sort(key=lambda pair: pair[0] != default)
    return ranked


def _profile_embedding(inputs: Inputs) -> tuple[str, str, float, str, dict[str, float]]:
    """(model, rule id, confidence, reason, signals) from F-REC-05."""
    code, asl = inputs.sig("code_ratio"), inputs.sig("avg_sentence_length")
    words = inputs.sig("total_words")
    if inputs.budget == "free" and inputs.has_gpu:
        return (
            "bge-m3",
            "free_gpu",
            conf.CONFIDENCE_REQUIREMENT,
            "Free budget with a GPU: a local multilingual model.",
            {},
        )
    if inputs.budget == "free":
        return (
            "all-MiniLM-L6-v2",
            "free",
            conf.CONFIDENCE_REQUIREMENT,
            "Free budget: a small local model.",
            {},
        )
    if code > 0.2:
        return (
            "jina-embeddings-v3", "code_heavy", conf.signal_confidence(code, 0.2),
            f"code_ratio {_g(code)} is above 0.2: a code-aware embedding model.",
            inputs.pick("code_ratio"),
        )  # fmt: skip
    if inputs.doc_type == "legal" or asl > 25:
        legal = inputs.doc_type == "legal"
        return (
            "voyage-3-large", "legal_or_long_sentences",
            conf.CONFIDENCE_REQUIREMENT if legal else conf.signal_confidence(asl, 25),
            "Legal text" if legal else f"avg_sentence_length {_g(asl)} (> 25)",
            inputs.pick("avg_sentence_length"),
        )  # fmt: skip
    if words > HUGE_CORPUS_WORDS:
        return (
            "text-embedding-3-small",
            "huge_corpus",
            conf.signal_confidence(words, HUGE_CORPUS_WORDS),
            f"total_words {_g(words)} (> 500000): an inexpensive general model.",
            inputs.pick("total_words"),
        )  # fmt: skip
    return (
        "text-embedding-3-small", "default", conf.CONFIDENCE_DEFAULT,
        "No rule matched, so the inexpensive general model is used.", {},
    )  # fmt: skip


def _requirements_embedding(inputs: Inputs) -> tuple[str, str, float, str, dict[str, float]]:
    if inputs.budget == "free":
        return (
            "all-MiniLM-L6-v2",
            "req_free",
            conf.CONFIDENCE_REQUIREMENT,
            "Free budget: a local model.",
            {},
        )
    if inputs.budget == "low":
        return (
            "text-embedding-3-small",
            "req_low",
            conf.CONFIDENCE_REQUIREMENT,
            "Low budget: the cheap hosted model.",
            {},
        )
    if inputs.doc_type in REGULATED:
        return (
            "voyage-3-large",
            "req_regulated",
            conf.CONFIDENCE_REQUIREMENT,
            f"{inputs.doc_type.capitalize()} text: a high-accuracy model.",
            {},
        )
    if inputs.doc_type == "code":
        return (
            "voyage-code-3",
            "req_code",
            conf.CONFIDENCE_REQUIREMENT,
            "Code: a code embedding model.",
            {},
        )
    return (
        "text-embedding-3-large",
        "req_default",
        conf.CONFIDENCE_DEFAULT,
        "The accurate general model.",
        {},
    )


def select_embedding(inputs: Inputs, vocab: Vocabulary) -> StageResult:
    r = _Resolver("embedding", inputs, vocab)
    pick = _profile_embedding if inputs.signals is not None else _requirements_embedding
    wanted, rule_id, confidence, why, signals = pick(inputs)
    ranked = ranked_embeddings(inputs, vocab)
    if not ranked:
        raise LookupError("no embedding model is available")
    chain = [model for model, _ in ranked]
    wanted_tech = vocab.get("embedding", wanted)
    over_budget = (
        wanted_tech is not None
        and wanted_tech.available
        and not _budget_ok(inputs.budget, wanted_tech.extra.get("catalogue") or {})
    )
    if over_budget:
        r.note(wanted, f"{wanted} exceeds the {inputs.budget} budget", "gated")
    else:
        chain.insert(0, wanted)
    tech, _ = r.first_usable(list(dict.fromkeys(chain)))
    fallback = wanted if tech.id != wanted else None
    matched = dict(ranked).get(tech.id, ())
    reasons = [why]
    if fallback is not None:
        reasons.append(
            f"Chosen by catalogue ranking for {inputs.doc_type} text"
            + (f" (matching {', '.join(matched)})" if matched else "")
            + " and the configured default."
        )
    primary = _primary(
        r, tech, fallback, rule_id=rule_id, confidence=confidence,
        strength=confidence if fallback is None else min(confidence, conf.CONFIDENCE_FALLBACK_CAP),
        reasons=reasons, signals=signals, params={"model": tech.id},
    )  # fmt: skip
    return StageResult(
        "embedding", primary, [], r.skipped, r.notes, signals,
        extra={"ranking": [model for model, _ in ranked]},
    )  # fmt: skip


STAGE_FUNCTIONS = {
    "chunking": select_chunking,
    "retrieval": select_retrieval,
    "reranking": select_reranking,
    "embedding": select_embedding,
}
