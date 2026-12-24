"""The recommendation engine (F-REC-01 .. F-REC-08).

``recommend`` takes content signals (the profile path) or, when none are given, the stated
requirements (the F-REC-08 path); both run the same four stage functions and produce the same
`Recommendation`: stages (primary, augmentations, skipped), margin-based confidence with its
published scale, a summary, a why-not entry for every technique that was not chosen, alternatives
and numeric cost / latency estimates (via ``cost.estimate``). Deterministic: the same inputs and
environment give the same output. Pure: no FastAPI or database imports.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from retrivex.cost import estimate as cost_estimate
from retrivex.cost.pricing import UnknownModelError
from retrivex.cost.rerank import RerankSpec, UnknownTechniqueError, rerank_cost
from retrivex.recommend import confidence as conf
from retrivex.recommend import evidence
from retrivex.recommend import why_not as why_not_mod
from retrivex.recommend.stages import STAGE_FUNCTIONS, Inputs, StageResult, budget_gate
from retrivex.recommend.vocabulary import (
    NONE_RERANKER,
    STAGES,
    Stage,
    Vocabulary,
    is_real_embedder,
)

CHARS_PER_WORD = 6  # corpus size estimate when only word counts are known
BASE_LATENCY_MS = 200
SLOW_RETRIEVAL_MS = 800
LLM_RERANK_MS = 2000
MODERATE_RERANK_MS = 300
LLM_RERANKERS = frozenset({"llm_pointwise", "llm_listwise"})
MODERATE_RERANKERS = frozenset({"cross_encoder", "bge", "cascade"})
ALTERNATIVE_CHAINS: dict[Stage, tuple[str, ...]] = {
    "chunking": ("recursive", "heading_based", "semantic", "sentence_window"),
    "retrieval": ("hybrid", "semantic", "mmr"),
    "reranking": ("flashrank", "cross_encoder", "llm_pointwise"),
    "embedding": (),
}
# After a neural embedding model a word-based rerank is never offered.
NEURAL_RERANK_ALTERNATIVES = ("cross_encoder", "bge", "llm_pointwise")
MAX_ALTERNATIVES_PER_STAGE = 2
COST_AUGMENTATIONS = {"hyde": "hyde", "multi_query": "multi_query", "query_expansion": "expansion"}


@dataclass(frozen=True)
class Recommendation:
    inputs: Inputs
    stages: dict[Stage, StageResult]
    overall_confidence: float
    summary: str
    why_not: list[dict[str, Any]]
    alternatives: list[dict[str, Any]]
    estimates: dict[str, Any]
    measured: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        i = self.inputs
        return {
            "status": "ok",
            "source": "rule_based",
            "provider": "rule_based",
            "mode": i.mode,
            "inputs": {
                "doc_type": i.doc_type,
                "corpus_size": i.corpus_size,
                "priority": i.priority,
                "budget": i.budget,
                "has_gpu": i.has_gpu,
                "has_metadata": i.has_metadata,
                "query_type": i.query_type,
                "signals": dict(i.signals) if i.signals is not None else None,
                "metrics": dict(i.metrics) if i.metrics is not None else None,
            },
            "corpus_size": i.corpus_size,
            "priority": i.priority,
            "budget": i.budget,
            "stages": {name: self.stages[name].as_dict() for name in STAGES},
            "confidence": {
                "overall": self.overall_confidence,
                "per_stage": {n: self.stages[n].primary.confidence for n in STAGES},
                "scale": conf.scale(),
            },
            "summary": self.summary,
            "warnings": list(self.stages["chunking"].extra.get("warnings", [])),
            "why_not": self.why_not,
            "alternatives": self.alternatives,
            "estimates": self.estimates,
            "measured": self.measured,
        }


def format_cost(usd: float) -> str:
    """`<$0.001` below a tenth of a cent, otherwise `~$X.XXX` (spec F-REC-08)."""
    return "<$0.001" if usd < 0.001 else f"~${usd:.3f}"


def _alternatives(
    vocab: Vocabulary, inputs: Inputs, results: dict[Stage, StageResult]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for stage in STAGES:
        result = results[stage]
        chosen = set(result.chosen_ids())
        chain = (
            list(result.extra.get("ranking", []))
            if stage == "embedding"
            else list(ALTERNATIVE_CHAINS[stage])
        )
        if stage == "reranking" and inputs.real_embedder:
            chain = list(NEURAL_RERANK_ALTERNATIVES)
        count = 0
        for tid in chain:
            tech = vocab.get(stage, tid)
            if tech is None or not tech.available or tech.id in chosen:
                continue
            if budget_gate(stage, tech.id, inputs.budget) is not None:
                continue
            if result.primary.id == NONE_RERANKER:
                reason = f"A reranker to try on your own questions. {tech.description}"
                if tech.id in ("cross_encoder", "bge"):
                    reason += f" {evidence.NOT_PICKED_AFTER_NEURAL[tech.id]}"
            else:
                reason = (
                    f"Next available {stage} option after {result.primary.id}. {tech.description}"
                )
            out.append({"stage": stage, "technique": tech.id, "reason": reason})
            count += 1
            if count >= MAX_ALTERNATIVES_PER_STAGE:
                break
    return out


def _rerank_spec(results: dict[Stage, StageResult], chunk_size: int) -> bool | RerankSpec:
    """The chosen reranker as `cost.estimate.query` prices it; True (the flat rate) when its
    method has no price of its own."""
    primary = results["reranking"].primary
    if primary.id == NONE_RERANKER:
        return False
    model = primary.params.get("model")
    spec = RerankSpec(
        method=primary.id,
        model=model if isinstance(model, str) else None,
        parameters=primary.params.get("parameters", {}),
        passage_chars=chunk_size,
    )
    try:  # unknown method shapes only: the prices here are not used
        rerank_cost(spec, utility_model="fake", embedding_model="retrivex-hash-384")
    except UnknownTechniqueError:
        return True
    return spec


def _estimates(
    inputs: Inputs,
    results: dict[Stage, StageResult],
    llm_model: str | None,
    max_doc_chars: int,
) -> dict[str, Any]:
    emb = results["embedding"].primary.id
    retrieval_ids = results["retrieval"].chosen_ids()
    cascade_methods = [
        s["method"]
        for s in results["reranking"].primary.params.get("parameters", {}).get("stages", [])
    ]
    latency = BASE_LATENCY_MS
    if any(t in retrieval_ids for t in ("hyde", "multi_query", "query_expansion", "sub_query")):
        latency += SLOW_RETRIEVAL_MS
    primary_rerank = results["reranking"].primary.id
    if LLM_RERANKERS & {primary_rerank, *cascade_methods}:
        latency += LLM_RERANK_MS
    elif primary_rerank in MODERATE_RERANKERS:
        latency += MODERATE_RERANK_MS
    basis = (
        "Per query: query embedding, generation of a 5-chunk answer, the reranker's model calls "
        "(none for an offline reranker), plus LLM augmentations; per corpus: embedding (and "
        "contextual) tokens. Prices "
        "are the dated, unverified table in cost.pricing. Latency: 200 ms base, +800 ms for LLM "
        "query rewrites, "
        "+2000 ms for an LLM reranker, +300 ms for a model reranker."
    )
    out: dict[str, Any] = {
        "status": "ok",
        "error": None,
        "cost_per_query_usd": None,
        "cost_per_query_text": None,
        "cost_breakdown": None,
        "ingestion_cost_usd": None,
        "estimated_chunks": None,
        "contextual_in_cost": None,
        "latency_ms": latency,
        "latency_text": f"~{latency}ms",
        "basis": basis,
        "prices_verified": False,
    }
    augmentations = [COST_AUGMENTATIONS[t] for t in retrieval_ids if t in COST_AUGMENTATIONS]
    try:
        chunk_size = int(results["chunking"].primary.params["chunk_size"])
        utility = llm_model or cost_estimate.DEFAULT_LLM_MODEL
        query = cost_estimate.query(
            embedding_model=emb,
            rerank=_rerank_spec(results, chunk_size),
            augmentation=augmentations,
            llm_model=utility,
            utility_model=utility,
        )
        out["cost_per_query_usd"] = query.per_query_cost
        out["cost_per_query_text"] = format_cost(query.per_query_cost)
        out["cost_breakdown"] = query.breakdown
        words = inputs.sig("total_words")
        if inputs.signals is not None and words > 0:
            params = results["chunking"].primary.params
            method = params.get("method")
            contextual = method == "contextual" or "contextual_retrieval" in retrieval_ids
            ingestion = cost_estimate.ingestion(
                int(words * CHARS_PER_WORD),
                chunk_size=int(params["chunk_size"]),
                overlap=int(params["overlap"]),
                embedding_model=emb,
                contextual=contextual,
                llm_model=utility,
                max_doc_chars=max_doc_chars,
                method=params.get("base_method") if method == "contextual" else method,
            )
            out["ingestion_cost_usd"] = ingestion.total_ingestion_cost
            out["estimated_chunks"] = ingestion.estimated_chunks
            out["contextual_in_cost"] = contextual
    except UnknownModelError as exc:
        out.update(status="partial", error=f"A price is missing: {exc}")
    return out


def _summary(inputs: Inputs, results: dict[Stage, StageResult], overall: float) -> str:
    parts = [f"{inputs.doc_type.capitalize()} content"]
    clauses: list[str] = []
    if inputs.signals is not None:
        if inputs.sig("heading_density") > 0.02:
            clauses.append("clear headings")
        if inputs.sig("code_ratio") > 0.1:
            clauses.append("code blocks")
        if inputs.sig("total_words") > 0:
            clauses.append(f"{inputs.sig('total_words'):,.0f} words")
    if clauses:
        parts.append(" with " + ", ".join(clauses))
    parts.append(
        f" in a {inputs.corpus_size} corpus ({inputs.priority} priority, {inputs.budget} budget)."
    )
    sentences = ["".join(parts)]
    for stage in STAGES:
        result = results[stage]
        p = result.primary
        unreranked = stage == "reranking" and p.id == NONE_RERANKER
        chosen = "no reranker" if unreranked else p.id
        text = f"{stage.capitalize()}: {chosen}"
        size = p.params.get("chunk_size")
        if stage == "chunking" and size is not None:
            text += f" {size}/{p.params.get('overlap')}"
        if result.augmentations:
            joined = "; optional re-orderings, not measured: " if unreranked else " with "
            text += joined + ", ".join(a.id for a in result.augmentations)
        if p.fallback_from:
            text += f" (substituted for {p.fallback_from}, which cannot run here)"
        sentences.append(text + ".")
    sentences.append(f"Overall confidence {overall:.2f}.")
    return " ".join(sentences)


def primaries_of(results: Mapping[Stage, StageResult]) -> dict[str, Any]:
    """The four primary choices in the form the calibration results store."""
    return conf.primary_config(
        results["chunking"].primary.params,
        results["retrieval"].primary.params,
        results["reranking"].primary.params,
        results["embedding"].primary.id,
    )


def recommend(
    vocab: Vocabulary,
    *,
    signals: Mapping[str, float] | None = None,
    doc_type: str = "general",
    corpus_size: str = "medium",
    priority: str = "accuracy",
    budget: str = "moderate",
    has_gpu: bool = False,
    has_metadata: bool = False,
    query_type: str = "factoid",
    llm_model: str | None = None,
    metrics: Mapping[str, Any] | None = None,
    reranking_for: str | None = None,
) -> Recommendation:
    """Recommend a pipeline.

    With ``signals`` the profile path runs (rules over the content signals); without them the
    requirements path runs (F-REC-08). The embedding default is the configured one.
    `reranking_for` names the embedding model that will be used, when the caller chose it: the
    reranking stage follows it, the embedding stage stays the rules' own pick.
    """
    inputs = Inputs(
        doc_type=doc_type,
        corpus_size=corpus_size,
        priority=priority,
        budget=budget,
        signals=signals,
        has_gpu=has_gpu,
        has_metadata=has_metadata,
        query_type=query_type,
        default_embedding=vocab.settings.default_embedding_model,
        metrics=metrics if signals is not None else None,
    )
    # The embedder is chosen first: the reranking rule depends on it.
    embedding = STAGE_FUNCTIONS["embedding"](inputs, vocab)
    model = reranking_for or embedding.primary.id
    inputs = replace(inputs, real_embedder=is_real_embedder(model), embedder=model)
    results: dict[Stage, StageResult] = {
        s: embedding if s == "embedding" else STAGE_FUNCTIONS[s](inputs, vocab) for s in STAGES
    }
    chosen = [c.confidence for s in STAGES for c in (results[s].primary, *results[s].augmentations)]
    overall = conf.overall(chosen)
    why = why_not_mod.build(vocab, inputs, results)
    measured = None
    if signals is not None:
        config = primaries_of(results)
        measured = conf.measured_prior(
            conf.calibration_path(vocab.settings.bench_results_dir, config["embedding"]),
            signals=signals,
            doc_type=doc_type,
            config=config,
        )
    return Recommendation(
        inputs=inputs,
        stages=results,
        overall_confidence=overall,
        summary=_summary(inputs, results, overall),
        why_not=why,
        alternatives=_alternatives(vocab, inputs, results),
        estimates=_estimates(
            inputs,
            results,
            llm_model or vocab.settings.llm_model,
            vocab.settings.contextual_max_doc_chars,
        ),
        measured=measured,
    )
