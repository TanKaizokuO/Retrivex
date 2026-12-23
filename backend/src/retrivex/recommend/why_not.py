"""Why-not entries (F-REC-07): one for every technique of every stage that was not chosen.

A stage function leaves a note for each rule it evaluated (with the signal values). Every other
technique gets a reason built here: the rule that would pick it with the measured values or stated
requirements, the chosen technique it already runs under, or the reason it cannot run. Embedding
models are covered like the other stages. Pure.
"""

from typing import Any

from retrivex.recommend import evidence
from retrivex.recommend.stages import Inputs, Note, StageResult
from retrivex.recommend.vocabulary import NONE_RERANKER, STAGES, Stage, Technique, Vocabulary


def _g(value: float) -> str:
    return f"{value:g}"


def _chunking_rule(tid: str, inputs: Inputs) -> tuple[str, tuple[str, ...]] | None:
    """(the rule that would select this chunker, with measured values; the signals it reads)."""
    if inputs.signals is None:
        stated = f"priority is {inputs.priority}, budget {inputs.budget}, type {inputs.doc_type}"
        rules = {
            "recursive": "recursive is for speed priority or when no requirement calls for more",
            "contextual": "contextual needs accuracy priority with an unlimited budget",
            "semantic": "semantic is for legal, medical and financial text",
            "code_aware": "code_aware is for code",
            "heading_based": "heading_based is for academic papers",
        }
        return (f"{rules[tid]}; {stated}", ()) if tid in rules else None
    sig = inputs.sig
    match tid:
        case "code_aware":
            return (
                f"code_aware needs code_ratio above 0.3; it is {_g(sig('code_ratio'))}",
                ("code_ratio",),
            )
        case "heading_based":
            return (
                "heading_based is not picked from content signals: with "
                f"{evidence.MEASURED_EMBEDDER} the headings rule did not beat the default in our "
                "benchmark (the offline hash embedder did favour it) and the deeper-headings rule "
                f"was never measured; measured heading_depth {_g(sig('heading_depth'))}, "
                f"heading_density {_g(sig('heading_density'))} and avg_paragraph_sentences "
                f"{_g(sig('avg_paragraph_sentences'))}",
                ("heading_depth", "heading_density", "avg_paragraph_sentences"),
            )
        case "sentence_window":
            return (
                "sentence_window is not picked from content signals: the question and short-text "
                "rules have not been measured; measured question_density "
                f"{_g(sig('question_density'))}, avg_paragraph_sentences "
                f"{_g(sig('avg_paragraph_sentences'))} and avg_sentence_length "
                f"{_g(sig('avg_sentence_length'))}",
                ("question_density", "avg_paragraph_sentences", "avg_sentence_length"),
            )
        case "semantic":
            return (
                "semantic is not picked from content signals: the long-sentence rule (above 25) "
                f"has not been measured; avg_sentence_length is {_g(sig('avg_sentence_length'))}",
                ("avg_sentence_length",),
            )
        case "paragraph":
            return (
                "paragraph is not picked from content signals: with "
                f"{evidence.MEASURED_EMBEDDER} the support rule did not beat the default in our "
                "benchmark (the offline hash embedder did favour it); the document type is "
                f"{inputs.doc_type}",
                ("total_words",),
            )
        case "recursive":
            return (
                "recursive 512/50 is the default unless code_ratio is above 0.3; it is "
                f"{_g(sig('code_ratio'))}",
                ("code_ratio",),
            )
        case "contextual":
            return (
                "contextual is a primary only for stated requirements (unlimited budget with "
                "accuracy priority); with content signals it is offered as an augmentation",
                ("total_words",),
            )
        case _:
            return None


def _retrieval_rule(tid: str, inputs: Inputs) -> tuple[str, tuple[str, ...]] | None:
    size, priority, query = inputs.corpus_size, inputs.priority, inputs.query_type
    if inputs.signals is not None:
        if tid == "semantic":
            diversity = inputs.sig("vocabulary_diversity")
            return (evidence.semantic_not_picked(size, diversity), ("vocabulary_diversity",))
        if tid == "hybrid":
            return (
                f"hybrid is the primary for every set of content signals; corpus is {size}",
                ("vocabulary_diversity",),
            )
        return None
    rules = {
        "semantic": f"semantic is for speed priority; priority is {priority}",
        "hybrid": "hybrid is the default when no requirement picks another strategy",
        "multi_query": f"multi_query is for analytical questions; query type is {query}",
        "adaptive": f"adaptive is for conversational questions; query type is {query}",
        "corrective": f"corrective needs an unlimited budget; budget is {inputs.budget}",
    }
    return (rules[tid], ()) if tid in rules else None


def _reranking_rule(tid: str, inputs: Inputs) -> tuple[str, tuple[str, ...]] | None:
    priority, budget = inputs.priority, inputs.budget
    words = f"total_words is {_g(inputs.sig('total_words'))}"
    if tid == NONE_RERANKER:
        text = (
            "none is picked after a neural embedding model; the embedder here is the offline "
            "hash, and a rerank helped it in our benchmark"
        )
        if inputs.signals is None:
            return text, ()
        return f"{text}; {words}", ("total_words",)
    if inputs.signals is not None:
        rules = {
            "cascade": f"cascade needs more than 50000 words without speed priority; {words}, "
            f"priority is {priority}",
            "cross_encoder": f"cross_encoder is for accuracy priority; priority is {priority}",
            "flashrank": f"flashrank is for speed priority; priority is {priority}",
            "bge": f"bge is for cost priority; priority is {priority}",
        }
        return (rules[tid], ("total_words",)) if tid in rules else None
    stated = f"priority is {priority}, budget {budget}, corpus {inputs.corpus_size}"
    rules = {
        "flashrank": "flashrank is for speed priority",
        "bge": "bge is for a free budget with a GPU",
        "cross_encoder": "cross_encoder is for a free budget without a GPU, and the default",
        "llm_listwise": "llm_listwise needs accuracy priority with an unlimited budget",
        "cascade": "cascade is for large corpora",
    }
    return (f"{rules[tid]}; {stated}", ()) if tid in rules else None


def _embedding_rule(tid: str, inputs: Inputs) -> tuple[str, tuple[str, ...]] | None:
    profile = inputs.signals is not None
    stated = f"budget is {inputs.budget}, type {inputs.doc_type}, GPU {inputs.has_gpu}"
    measured = (
        f"code_ratio {_g(inputs.sig('code_ratio'))}, avg_sentence_length "
        f"{_g(inputs.sig('avg_sentence_length'))}, total_words {_g(inputs.sig('total_words'))}"
    )
    if profile:
        stated = f"{stated}, {measured}"
    rules = {
        "bge-m3": "bge-m3 is for a free budget with a GPU",
        "all-MiniLM-L6-v2": "all-MiniLM-L6-v2 is for a free budget",
        "jina-embeddings-v3": "jina-embeddings-v3 is for code_ratio above 0.2",
        "voyage-3-large": "voyage-3-large is for legal text or avg_sentence_length above 25"
        if profile
        else "voyage-3-large is for legal, medical and financial text",
        "voyage-code-3": "voyage-code-3 is for code when requirements are stated",
        "text-embedding-3-small": "text-embedding-3-small is the default and the huge-corpus choice"
        if profile
        else "text-embedding-3-small is for a low budget",
        "text-embedding-3-large": "text-embedding-3-large is the default for stated requirements",
    }
    signals = ("code_ratio", "avg_sentence_length", "total_words") if profile else ()
    return (f"{rules[tid]}; {stated}", signals) if tid in rules else None


RULES = {
    "chunking": _chunking_rule,
    "retrieval": _retrieval_rule,
    "reranking": _reranking_rule,
    "embedding": _embedding_rule,
}


def _runs_under(
    tech: Technique, vocab: Vocabulary, results: dict[Stage, StageResult]
) -> str | None:
    """The chosen technique that already executes this one, if any."""
    target = f"{tech.stage}:{tech.id}"
    for stage in STAGES:
        for tid in results[stage].chosen_ids():
            chosen = vocab.get(stage, tid)
            if chosen is not None and chosen.executes_as == target:
                return chosen.id
    return None


def _explain(
    tech: Technique,
    vocab: Vocabulary,
    inputs: Inputs,
    results: dict[Stage, StageResult],
) -> tuple[str, str, dict[str, float]]:
    """(reason, status, signals) for a technique no stage rule left a note about."""
    result = results[tech.stage]
    rule = RULES[tech.stage](tech.id, inputs)
    text, signals = (rule[0], inputs.pick(*rule[1])) if rule else ("", {})
    if not tech.available:
        problem = f"{tech.id} cannot run here: {tech.reason or tech.status}"
        return f"{problem}. {text}" if text else problem, "unavailable", signals
    under = _runs_under(tech, vocab, results)
    if under is not None:
        return f"{tech.id} already runs as part of {under}", "not_selected", signals
    primary = result.primary
    if not text:
        text = f"no recommendation rule selects {tech.id}"
        if tech.stage == "embedding":
            ranking = result.extra.get("ranking", [])
            text = (
                f"{tech.id} ranks #{ranking.index(tech.id) + 1} of the models within budget for "
                f"{inputs.doc_type} text"
                if tech.id in ranking
                else f"{tech.id} does not fit the {inputs.budget} budget"
            )
    return f"{text}. The rule {primary.rule_id} chose {primary.id}", "not_selected", signals


def build(
    vocab: Vocabulary, inputs: Inputs, results: dict[Stage, StageResult]
) -> list[dict[str, Any]]:
    """Every non-chosen technique of every stage, in vocabulary order."""
    entries: list[dict[str, Any]] = []
    for stage in STAGES:
        result = results[stage]
        chosen = set(result.chosen_ids())
        for tech in vocab.stage(stage):
            if tech.id in chosen:
                continue
            note: Note | None = result.notes.get(tech.id)
            if note is not None:
                reason, status, signals = note.reason, note.status, note.signals
            else:
                reason, status, signals = _explain(tech, vocab, inputs, results)
            if not signals and inputs.signals is not None:
                signals = dict(result.rule_signals) or inputs.pick("total_words")
            entries.append(
                {
                    "stage": stage,
                    "technique": tech.id,
                    "status": status,
                    "available": tech.available,
                    "reason": reason,
                    "signals": signals,
                }
            )
    return entries
