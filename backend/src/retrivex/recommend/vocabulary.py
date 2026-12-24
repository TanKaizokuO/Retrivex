"""The one vocabulary (decision D5, D8-D11), built from the live registries.

Every technique the recommender can name, and every id a pipeline node can use, is listed here
with its stage and whether it can run right now: chunkers (`chunking.registry`), retrievers
(`retrieval.registry`), rerankers (`rerank.registry`) and embedding models
(`providers.embeddings.catalogue`, plus the models the spec names that this build cannot
instantiate, flagged `unsupported`). Techniques the recommender defines on top of the registries
(`parent_child`, `bm25_boost`, ...) say what they execute as, or are `planned` when they cannot run.
The engine only ever chooses an `available` entry; the rest appear in why-not and alternatives.

Aliases (spec names) resolve to the one id: `dense` is `semantic`, `query_decomposition` is
`sub_query`, `document_summary_index` is `document_summary`, `metadata_filtering` is
`metadata_filter`, `mmr_diversity` is `diversity`, `listwise_llm` is `llm_listwise`.

Pure: no FastAPI or database imports. `build` takes the settings (key availability).
"""

from dataclasses import dataclass, field, replace
from typing import Any, Literal

from retrivex.analysis.classify import DOC_TYPES
from retrivex.chunking import registry as chunking_registry
from retrivex.chunking.base import DEFAULT_CHUNK_SIZE, DEFAULT_OVERLAP
from retrivex.config import Settings
from retrivex.pipeline.schema import CONFIG_MODELS
from retrivex.providers.embeddings.catalogue import (
    UNSUPPORTED_MODELS,
    canonical,
    find_spec,
    list_catalogue,
)
from retrivex.providers.errors import ProviderUnavailable
from retrivex.providers.llm.base import get_llm
from retrivex.rerank import registry as rerank_registry
from retrivex.retrieval import registry as retrieval_registry
from retrivex.retrieval.base import (
    DEFAULT_ALPHA,
    DEFAULT_FETCH_K,
    DEFAULT_MMR_LAMBDA,
    DEFAULT_TOP_K,
    RRF_K,
)

Stage = Literal["chunking", "retrieval", "reranking", "embedding"]
STAGES: tuple[Stage, ...] = ("chunking", "retrieval", "reranking", "embedding")

PRIORITIES = ("accuracy", "speed", "cost")
BUDGETS = ("free", "low", "moderate", "high", "unlimited")
CORPUS_SIZES = ("small", "medium", "large")
QUERY_TYPES = ("factoid", "multi-hop", "analytical", "conversational")

# "No reranker" as a choice of the reranking stage. It is not a method of `rerank.registry`: a
# client leaves the `rerank` block out.
NONE_RERANKER = "none"

NODE_TYPES: tuple[tuple[str, str], ...] = (
    ("source", "Source documents"),
    ("chunker", "Chunker"),
    ("embedder", "Embedder"),
    ("vector_store", "Vector store"),
    ("retriever", "Retriever"),
    ("reranker", "Reranker"),
    ("generator", "Generator"),
)

# Models the spec names that the embedding factory cannot build (id -> provider); the catalogue
# has the first four, `voyage-code-3` comes from the requirements-driven rules (F-REC-08).
SPEC_ONLY_EMBEDDINGS: dict[str, str] = {**UNSUPPORTED_MODELS, "voyage-code-3": "voyage"}
UNSUPPORTED_REASON = "this build has no client for it, so it cannot be chosen"

Status = Literal["available", "unavailable", "deferred", "planned", "unsupported"]


@dataclass(frozen=True)
class Technique:
    id: str
    stage: Stage
    label: str
    description: str
    status: Status
    reason: str | None = None
    origin: Literal["registry", "recommender"] = "registry"
    executes_as: str | None = None  # "<stage>:<registry id>" or the registry id
    aliases: tuple[str, ...] = ()
    needs_llm: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        return self.status == "available"

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "stage": self.stage,
            "label": self.label,
            "description": self.description,
            "status": self.status,
            "available": self.available,
            "reason": self.reason,
            "origin": self.origin,
            "executes_as": self.executes_as,
            "aliases": list(self.aliases),
            "needs_llm": self.needs_llm,
            **self.extra,
        }


class Vocabulary:
    """Lookup over the techniques of every stage."""

    def __init__(self, techniques: list[Technique], settings: Settings) -> None:
        self.techniques = techniques
        self.settings = settings
        self._by_key: dict[tuple[str, str], Technique] = {}
        for t in techniques:
            self._by_key[(t.stage, t.id)] = t
            for alias in t.aliases:
                self._by_key.setdefault((t.stage, alias), t)

    def get(self, stage: Stage, technique_id: str) -> Technique | None:
        """The technique for an id or alias, or None."""
        return self._by_key.get((stage, technique_id))

    def stage(self, stage: Stage) -> list[Technique]:
        return [t for t in self.techniques if t.stage == stage]

    def is_available(self, stage: Stage, technique_id: str) -> bool:
        found = self.get(stage, technique_id)
        return found is not None and found.available

    def ids(self, stage: Stage, *, available_only: bool = False) -> list[str]:
        return [t.id for t in self.stage(stage) if t.available or not available_only]

    def as_dict(self) -> dict[str, Any]:
        return {
            "stages": {s: [t.as_dict() for t in self.stage(s)] for s in STAGES},
            "node_types": [
                {
                    "type": name,
                    "label": label,
                    "config_schema": CONFIG_MODELS[name].model_json_schema(),
                }
                for name, label in NODE_TYPES
            ],
            "node_types_note": "Config schemas per node type; connection rules are at "
            "GET /pipelines/rules.",
            "enums": {
                "doc_types": list(DOC_TYPES),
                "priorities": list(PRIORITIES),
                "budgets": list(BUDGETS),
                "corpus_sizes": list(CORPUS_SIZES),
                "query_types": list(QUERY_TYPES),
            },
            "defaults": {
                "chunk_size": DEFAULT_CHUNK_SIZE,
                "overlap": DEFAULT_OVERLAP,
                "top_k": DEFAULT_TOP_K,
                "alpha": DEFAULT_ALPHA,
                "mmr_lambda": DEFAULT_MMR_LAMBDA,
                "fetch_k": DEFAULT_FETCH_K,
                "rrf_k": RRF_K,
                "embedding_model": self.settings.default_embedding_model,
            },
            "units": {"chunk_size": "characters", "overlap": "characters"},
        }


def _status_of(status: str) -> Status:
    return status if status in ("available", "unavailable", "deferred", "planned") else "planned"  # type: ignore[return-value]


_RETRIEVAL_ALIASES = {
    "semantic": ("dense", "vector"),
    "sub_query": ("query_decomposition",),
    "document_summary": ("document_summary_index",),
    "metadata_filter": ("metadata_filtering",),
    "query_expansion": ("expansion",),
}

_RERANK_ALIASES = {"diversity": ("mmr_diversity",), "llm_listwise": ("listwise_llm",)}


def _chunking() -> list[Technique]:
    out: list[Technique] = []
    for spec in chunking_registry.list_specs():
        out.append(
            Technique(
                id=spec.name,
                stage="chunking",
                label=spec.name.replace("_", " ").capitalize(),
                description=spec.description,
                status="available" if spec.implemented else "planned",
                reason=None if spec.implemented else "not implemented yet",
                executes_as=spec.name,
                needs_llm=spec.needs_llm,
                extra={
                    "params": list(spec.params),
                    "size_controlled": spec.size_controlled,
                    "needs_embedder": spec.needs_embedder,
                },
            )
        )
    parent = retrieval_registry.get_info("parent_document")
    out.append(
        Technique(
            id="parent_child",
            stage="chunking",
            label="Parent-child",
            description="Retrieves small chunks but returns the surrounding parent section "
            "(small-to-big neighbour expansion, D19).",
            status="available" if parent.available else "unavailable",
            reason=None if parent.available else parent.reason,
            origin="recommender",
            executes_as="retrieval:parent_document",
        )
    )
    contextual = chunking_registry.get_spec("contextual")
    out.append(
        Technique(
            id="summary_augmented",
            stage="chunking",
            label="Section-context augmented",
            description="Adds a per-chunk context (document title and heading path; an LLM "
            "context is optional) to what is embedded. Runs as the contextual chunker (D21).",
            status="available" if contextual.implemented else "planned",
            origin="recommender",
            executes_as="chunking:contextual",
        )
    )
    out.append(
        Technique(
            id="formula_preserving",
            stage="chunking",
            label="Formula preserving",
            description="Keeps a formula inside one chunk.",
            status="planned",
            reason="no chunker in this build guards formulas; the decision function only notes "
            "when formulas were detected",
            origin="recommender",
        )
    )
    return out


def _retrieval() -> list[Technique]:
    out: list[Technique] = []
    for info in retrieval_registry.list_strategies():
        out.append(
            Technique(
                id=info.name,
                stage="retrieval",
                label=info.label,
                description=info.description,
                status="available" if info.available else _status_of(info.status),
                reason=info.reason,
                executes_as=info.name if info.available else None,
                aliases=_RETRIEVAL_ALIASES.get(info.name, ()),
                needs_llm=info.needs_llm,
                extra={"needs_vector": info.needs_vector, "in_guide": info.in_guide},
            )
        )
    hybrid = retrieval_registry.get_info("hybrid")
    contextual = chunking_registry.get_spec("contextual")
    extras: tuple[Technique, ...] = (
        Technique(
            id="bm25_boost",
            stage="retrieval",
            label="Keyword boost",
            description="Hybrid retrieval with more weight on the keyword score (alpha 0.5).",
            status="available" if hybrid.available else "unavailable",
            origin="recommender",
            executes_as="retrieval:hybrid",
        ),
        Technique(
            id="graph_rag",
            stage="retrieval",
            label="Graph RAG",
            description="Follows entity and cross-reference links between chunks.",
            status="planned",
            reason="no graph index is built in this release",
            origin="recommender",
        ),
        Technique(
            id="multi_hop",
            stage="retrieval",
            label="Multi-hop",
            description="Chains retrievals through cross-references.",
            status="planned",
            reason="no multi-hop retriever is built in this release",
            origin="recommender",
        ),
        Technique(
            id="contextual_retrieval",
            stage="retrieval",
            label="Contextual retrieval",
            description="Embeds each chunk with a generated context (about 2 to 9 USD per "
            "million document tokens with an LLM, more for longer documents; the offline context "
            "is free).",
            status="available" if contextual.implemented else "planned",
            origin="recommender",
            executes_as="chunking:contextual",
            needs_llm=False,
        ),
        Technique(
            id="multi_scale_indexing",
            stage="retrieval",
            label="Multi-scale indexing",
            description="Indexes chunk sizes 128, 512 and 1024 and fuses results with RRF.",
            status="planned",
            reason="one index per chunk size per project is not built in this release",
            origin="recommender",
        ),
    )
    return [*out, *extras]


def _reranking() -> list[Technique]:
    out: list[Technique] = []
    for entry in rerank_registry.list_methods():
        name = str(entry["name"])
        status = _status_of(str(entry["status"]))
        out.append(
            Technique(
                id=name,
                stage="reranking",
                label=str(entry["label"]),
                description=str(entry["description"]),
                status=status,
                reason=entry["reason"],
                executes_as=name if status == "available" else None,
                aliases=(*entry["aliases"], *_RERANK_ALIASES.get(name, ())),
                needs_llm=entry["needs"] == "llm",
                extra={
                    "implementation": entry["implementation"],
                    "score_kind": entry["score_kind"],
                    "needs": entry["needs"],
                },
            )
        )
    out.append(
        Technique(
            id=NONE_RERANKER,
            stage="reranking",
            label="No reranker",
            description="Keeps the retriever's order: nothing reranks the passages by relevance. "
            "An optional re-ordering (lost_in_middle, diversity) can still be added.",
            status="available",
            origin="recommender",
            executes_as=f"reranking:{NONE_RERANKER}",
        )
    )
    return out


def _embedding(settings: Settings) -> list[Technique]:
    out: list[Technique] = []
    for entry in list_catalogue(settings):
        available = bool(entry["available"])
        out.append(
            Technique(
                id=str(entry["id"]),
                stage="embedding",
                label=str(entry["name"]),
                description=str(entry["notes"]),
                status="available" if available else "unavailable",
                reason=entry["unavailable_reason"],
                executes_as=str(entry["id"]) if available else None,
                extra={"catalogue": entry},
            )
        )
    for model_id, provider in SPEC_ONLY_EMBEDDINGS.items():
        out.append(
            Technique(
                id=model_id,
                stage="embedding",
                label=model_id,
                description=f"{provider} model named by the recommendation rules.",
                status="unsupported",
                reason=f"{provider} embeddings: {UNSUPPORTED_REASON}",
                origin="recommender",
                extra={"catalogue": None},
            )
        )
    return out


def is_real_embedder(model_id: str) -> bool:
    """Whether the model ranks by meaning: any but the offline `retrivex-hash-*` ones."""
    spec = find_spec(canonical(model_id))
    return spec is None or spec.provider != "retrivex"


def _llm_problem(settings: Settings) -> str | None:
    """Why no language model can be built (offline `fake` counts as one), or None."""
    try:
        get_llm(settings)
    except ProviderUnavailable as exc:
        return exc.message
    return None


def build(settings: Settings) -> Vocabulary:
    """The vocabulary for the current environment (keys and extras decide availability)."""
    techniques = [*_chunking(), *_retrieval(), *_reranking(), *_embedding(settings)]
    problem = _llm_problem(settings)
    if problem is not None:
        techniques = [
            replace(t, status="unavailable", reason=problem, executes_as=None)
            if t.needs_llm and t.available
            else t
            for t in techniques
        ]
    return Vocabulary(techniques, settings)
