"""Why-not entries (F-REC-07): one for every technique of every stage that was not chosen.

A stage function leaves a note for each rule it evaluated (with the signal values). Techniques the
rules never mention get a reason built here: either a statement of the rule that would pick them,
with the measured values, or the reason they cannot run. Embedding models are covered like the other
stages. Pure.
"""

from typing import Any

from retrivex.recommend.stages import Inputs, Note, StageResult
from retrivex.recommend.vocabulary import STAGES, Stage, Technique, Vocabulary

_NO_SIGNALS = "the requirements path has no content signals, so this rule was not measured"


def _g(value: float) -> str:
    return f"{value:g}"


def _chunking_trigger(tech: Technique, inputs: Inputs) -> tuple[str, dict[str, float]]:
    """What would have selected this chunker, with the measured values."""
    if inputs.signals is None:
        return _NO_SIGNALS, {}
    s = inputs.pick
    sig = inputs.sig
    match tech.id:
        case "code_aware":
            return (
                f"code_aware needs code_ratio above 0.3; it is {_g(sig('code_ratio'))}",
                s("code_ratio"),
            )
        case "heading_based":
            return (
                "heading_based needs heading_depth of 3+ with avg_paragraph_sentences above 3, or "
                f"heading_density above 0.03 with avg_paragraph_sentences above 2; measured "
                f"heading_depth {_g(sig('heading_depth'))}, heading_density "
                f"{_g(sig('heading_density'))}, avg_paragraph_sentences "
                f"{_g(sig('avg_paragraph_sentences'))}",
                s("heading_depth", "heading_density", "avg_paragraph_sentences"),
            )
        case "sentence_window":
            return (
                "sentence_window needs question_density above 0.05, or short paragraphs "
                "(avg_paragraph_sentences below 3) and short sentences (avg_sentence_length below "
                f"15); measured {_g(sig('question_density'))}, "
                f"{_g(sig('avg_paragraph_sentences'))} and {_g(sig('avg_sentence_length'))}",
                s("question_density", "avg_paragraph_sentences", "avg_sentence_length"),
            )
        case "semantic":
            return (
                f"semantic needs avg_sentence_length above 25; it is {_g(sig('avg_sentence_length'))}",
                s("avg_sentence_length"),
            )
        case "paragraph":
            return (
                f"paragraph is the rule for support documents; the document type is "
                f"{inputs.doc_type}",
                {},
            )
        case "recursive":
            return (
                "recursive is the default and the choice for table-heavy text (table_ratio above "
                f"0.1); table_ratio is {_g(sig('table_ratio'))}",
                s("table_ratio"),
            )
        case "contextual":
            return (
                "contextual chunking is chosen as a primary only on the requirements path "
                "(unlimited budget with accuracy priority); it is offered as the "
                "contextual_retrieval augmentation for medium and large corpora",
                {},
            )
        case _:
            return (
                f"no decision rule selects {tech.id}: it ignores document structure, so it stays "
                "a baseline for comparison",
                {},
            )


def _generic(stage: Stage, tech: Technique, result: StageResult) -> tuple[str, dict[str, float]]:
    primary = result.primary
    return (
        f"the {stage} rule {primary.rule_id} chose {primary.id} ({primary.reasons[0]}) and no "
        f"rule selects {tech.id} instead",
        dict(result.rule_signals),
    )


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
            elif not tech.available:
                reason = f"{tech.id} cannot run here: {tech.reason or tech.status}"
                status, signals = "unavailable", {}
            elif stage == "chunking":
                text, signals = _chunking_trigger(tech, inputs)
                reason, status = text, "not_selected"
            else:
                reason, signals = _generic(stage, tech, result)
                status = "not_selected"
            if not signals:
                signals = dict(result.rule_signals)
            entries.append(
                {
                    "stage": stage,
                    "technique": tech.id,
                    "status": status,
                    "available": tech.available,
                    "reason": reason[:1].upper() + reason[1:],
                    "signals": signals,
                }
            )
    return entries
