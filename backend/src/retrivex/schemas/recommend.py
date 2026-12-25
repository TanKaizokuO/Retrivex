"""Recommender, suggestion and vocabulary schemas (F-REC-01 .. F-REC-08, F-SUG-03, F-SUG-06)."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from retrivex.analysis.profile import MAX_PROFILE_CHARS
from retrivex.schemas.common import Budget, Priority

CorpusSize = Literal["small", "medium", "large"]
QueryType = Literal["factoid", "multi-hop", "analytical", "conversational"]
SupportedDocType = Literal[
    "general", "legal", "financial", "support", "medical", "technical", "academic", "code"
]
SignalValue = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class ProfileInput(BaseModel):
    """A content profile: the response of `/suggest/profile`, or just `content_signals` (from an
    analysis) with whatever else is known. The same profile gets the same recommendation from
    every endpoint."""

    model_config = ConfigDict(extra="forbid")

    content_signals: dict[str, SignalValue] = Field(max_length=100)
    doc_type: str | None = Field(default=None, max_length=50)
    total_words: int | None = Field(default=None, ge=0)
    repetition_score: float = Field(default=0, ge=0, le=1)
    has_complex_structure: bool = False
    content_density: float = Field(default=0, ge=0, allow_inf_nan=False)
    language_complexity: Literal["simple", "moderate", "complex"] = "simple"
    code_block_count: int = Field(default=0, ge=0)
    # The rest of the profiler's response: accepted so it can be sent back whole, not read.
    doc_type_confidence: float | None = None
    doc_type_source: str | None = None
    total_chars: int | None = None
    avg_sentence_length: float | None = None
    total_paragraphs: int | None = None
    avg_paragraph_length: float | None = None
    vocabulary_diversity: float | None = None
    heading_count: int | None = None
    table_count: int | None = None
    list_count: int | None = None
    top_topics: list[str] | None = None


class RecommendRequest(BaseModel):
    """With `profile` the rules run over its content signals; without it they run over the stated
    requirements (F-REC-08). `doc_type` is free text: an unlisted type gets the general rules."""

    model_config = ConfigDict(extra="forbid")

    profile: ProfileInput | None = None
    doc_type: str | None = Field(default=None, max_length=50)
    corpus_size: CorpusSize = "medium"
    priority: Priority = "accuracy"
    budget: Budget = "moderate"
    has_gpu: bool = False
    has_metadata: bool = False
    query_type: QueryType = "factoid"


class ProjectRecommendRequest(BaseModel):
    """Anything left out comes from the project's stored analysis, then the defaults."""

    model_config = ConfigDict(extra="forbid")

    corpus_size: CorpusSize | None = None
    priority: Priority | None = None
    budget: Budget | None = None
    has_gpu: bool = False
    has_metadata: bool = False
    query_type: QueryType = "factoid"


class SuggestRecommendRequest(BaseModel):
    """`text` or `profile` is required; `profile` wins when both are present."""

    model_config = ConfigDict(extra="forbid")

    text: str | None = Field(default=None, min_length=1, max_length=MAX_PROFILE_CHARS)
    profile: ProfileInput | None = None
    doc_type: SupportedDocType | None = None
    corpus_size: CorpusSize = "medium"
    priority: Priority = "accuracy"
    budget: Budget = "moderate"
    has_gpu: bool = False
    has_metadata: bool = False
    query_type: QueryType = "factoid"

    @model_validator(mode="after")
    def _text_or_profile(self) -> "SuggestRecommendRequest":
        if self.profile is None and self.text is None:
            raise ValueError("either `text` or `profile` is required")
        if self.profile is not None and self.profile.doc_type not in (
            None,
            *SupportedDocType.__args__,  # type: ignore[attr-defined]
        ):
            raise ValueError("profile.doc_type is not a supported document type")
        return self


class ChoiceOut(BaseModel):
    id: str
    label: str
    strength: float
    confidence: float
    rule_id: str
    reasons: list[str]
    signals: dict[str, float]
    params: dict[str, Any]
    executes_as: str | None
    fallback_from: str | None
    cost_note: str | None


class SkippedOut(BaseModel):
    id: str
    strength: float
    status: str  # unavailable | gated | not_supported
    reason: str
    signals: dict[str, float]


class StageOut(BaseModel):
    stage: str
    primary: ChoiceOut
    augmentations: list[ChoiceOut]
    skipped: list[SkippedOut]
    decision: dict[str, Any] | None = None  # chunking: the decision function's output
    warnings: list[str] = Field(default_factory=list)  # chunking: modifier warnings
    ranking: list[str] | None = None  # embedding: usable models, best first


class StagesOut(BaseModel):
    chunking: StageOut
    retrieval: StageOut
    reranking: StageOut
    embedding: StageOut


class ScalePointOut(BaseModel):
    value: float
    meaning: str


class ScaleOut(BaseModel):
    points: list[ScalePointOut]
    formula: str


class ConfidenceOut(BaseModel):
    overall: float
    per_stage: dict[str, float]
    scale: ScaleOut


class WhyNotOut(BaseModel):
    stage: str
    technique: str
    status: str  # not_selected | unavailable | gated | not_evaluated | not_supported
    available: bool
    reason: str
    signals: dict[str, float]


class AlternativeOut(BaseModel):
    stage: str
    technique: str
    reason: str


class EstimatesOut(BaseModel):
    status: Literal["ok", "partial"]
    error: str | None = None
    latency_ms: int
    latency_text: str
    basis: str
    prices_verified: bool
    cost_per_query_usd: float | None = None
    cost_per_query_text: str | None = None
    cost_breakdown: dict[str, float] | None = None
    ingestion_cost_usd: float | None = None
    estimated_chunks: int | None = None
    contextual_in_cost: bool | None = None


class MeasuredOut(BaseModel):
    """The benchmark result of this recommendation's primary choices on the sample corpus (P22)."""

    rank: int  # 1 + cells with a strictly higher MRR@10
    regret: float  # best cell's MRR@10 minus this one's
    cells: int
    tied_cells: int  # other cells with the same MRR@10
    metric: str
    group: str
    measured_config: str
    note: str


class RecommendationFailed(BaseModel):
    """What an analysis holds when the recommender could not run."""

    status: Literal["failed"]
    error: str


class RecommendationBrief(BaseModel):
    """One file of a corpus: the corpus result carries the full recommendation."""

    status: Literal["ok", "failed"]
    error: str | None
    confidence: float | None


class ChunkingChoice(BaseModel):
    method: str
    chunk_size: int  # characters
    overlap: int  # characters


class RetrievalChoice(BaseModel):
    strategy: str
    augmentation: Literal["hyde", "multi_query", "expansion"] | None


class RerankingChoice(BaseModel):
    method: str
    parameters: dict[str, Any]  # as `rerank.parameters` of the query API takes them


class PipelineChoices(BaseModel):
    """The primary picks in the form the query and chunking APIs take."""

    chunking: ChunkingChoice
    retrieval: RetrievalChoice
    reranking: RerankingChoice | None  # None: no reranker
    embedding_model: str


class RecommendationOut(BaseModel):
    status: Literal["ok"]
    source: str
    provider: str
    mode: Literal["profile", "requirements"]
    inputs: dict[str, Any]
    corpus_size: str
    priority: str
    budget: str
    stages: StagesOut
    confidence: ConfidenceOut
    summary: str
    warnings: list[str]
    why_not: list[WhyNotOut]
    alternatives: list[AlternativeOut]
    estimates: EstimatesOut
    measured: MeasuredOut | None = None
    # Set by an analysis (the size of the corpus); left out otherwise.
    file_count: int | None = Field(default=None, exclude_if=lambda value: value is None)


class RecommendationAnswerOut(RecommendationOut):
    """What `POST /recommend` answers: the recommendation, with the picks as a pipeline can use
    them (`choices`, which an analysis returns beside its recommendation)."""

    choices: PipelineChoices


class SuggestionOut(BaseModel):
    doc_type: str
    chunking_method: str
    chunk_size: int  # characters
    chunk_overlap: int  # characters
    embedding_model: str
    retrieval_strategy: str
    reranker: str
    confidence: float
    reasoning: str
    warnings: list[str]
    relevance: float | None  # alternatives: why this document type was picked


class SuggestRecommendOut(BaseModel):
    primary: SuggestionOut
    alternatives: list[SuggestionOut]
    profile: dict[str, Any]
    recommendation: RecommendationOut


class TechniqueOut(BaseModel):
    """One technique. Stage-specific fields (chunker params, the embedding catalogue entry, ...)
    are passed through."""

    model_config = ConfigDict(extra="allow")

    id: str
    stage: str
    label: str
    description: str
    status: str  # available | unavailable | deferred | planned | unsupported
    available: bool
    reason: str | None
    origin: str  # registry | recommender
    executes_as: str | None
    aliases: list[str]
    needs_llm: bool


class NodeTypeOut(BaseModel):
    type: str
    label: str
    config_schema: dict[str, Any] | None


class VocabularyLimitsOut(BaseModel):
    max_upload_mb: int  # one file
    zip_max_total_mb: int  # uncompressed
    zip_max_entries: int


class VocabularyLlmOut(BaseModel):
    configured: bool  # false: the offline stub answers
    default_model: str | None
    models: list[str]  # ids a request may name


class VocabularyOut(BaseModel):
    stages: dict[str, list[TechniqueOut]]
    node_types: list[NodeTypeOut]
    node_types_note: str
    enums: dict[str, list[str]]
    defaults: dict[str, int | float | str]
    units: dict[str, str]
    limits: VocabularyLimitsOut
    file_types: dict[str, str]  # extension (with its dot) -> document type
    llm: VocabularyLlmOut


class ExplainedRecommendation(BaseModel):
    """A `primary` or alternative of `/suggest/recommend`, sent back as it came."""

    model_config = ConfigDict(extra="forbid")

    doc_type: str = Field(max_length=50)
    chunking_method: str = Field(max_length=50)
    chunk_size: int = Field(ge=0)
    chunk_overlap: int = Field(ge=0)
    embedding_model: str = Field(max_length=100)
    retrieval_strategy: str = Field(max_length=50)
    reranker: str = Field(max_length=50)
    confidence: float = Field(ge=0, le=1)
    reasoning: str = Field(default="", max_length=4000)
    warnings: list[Annotated[str, Field(max_length=500)]] = Field(
        default_factory=list, max_length=20
    )
    relevance: float | None = None


class ExplainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: ProfileInput
    recommendation: ExplainedRecommendation


class ExplainOut(BaseModel):
    explanation: str
    source: Literal["llm", "rules"]
    reason: str | None  # why the rule text is used instead of the model's
    provider: str | None
    model: str | None
