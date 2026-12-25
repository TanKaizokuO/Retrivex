"""Project request and response schemas (F-PRJ-01)."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from retrivex.schemas.analysis import RecommendedConfig
from retrivex.schemas.common import Budget, Priority
from retrivex.schemas.recommend import PipelineChoices, RecommendationFailed, RecommendationOut

# The ids of `services.project_templates.TEMPLATES`.
TemplateId = Literal["legal", "code", "academic", "financial", "support", "blank"]


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    template: TemplateId = "blank"


class TemplateChunkingOut(BaseModel):
    method: str
    chunk_size: int
    overlap: int


class ProjectTemplateOut(BaseModel):
    id: TemplateId
    name: str
    description: str
    chunking: TemplateChunkingOut | None


class ProjectStatsOut(BaseModel):
    """Totals over the caller's projects of one status."""

    status: Literal["active", "archived"]
    projects: int
    files: int
    chunks: int
    document_types: int  # distinct `dominant_doc_type` values


class ProjectUpdate(BaseModel):
    """All fields optional. `status` is validated in the route so an invalid value is a 400."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    status: str | None = None


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    status: str
    total_files: int
    total_chunks: int
    dominant_doc_type: str | None
    created_at: datetime
    updated_at: datetime


class ProjectFileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    filename: str
    original_filename: str
    file_type: str
    file_size_bytes: int
    status: str
    is_processed: bool


class ChunkSettingsOut(BaseModel):
    """Stored chunks that share their settings, as their rows record them."""

    method: str
    base_method: str | None
    chunk_size: int
    overlap: int
    files: int
    chunks: int
    # False when the rows do not hold everything that shapes such chunks (window or threshold
    # settings, a model's context): equal values then do not prove equal chunks.
    fully_recorded: bool


class _Stored(BaseModel):
    """A response model of JSON kept on the project: every key is in the answer."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class SelectedTechniqueOut(_Stored):
    id: str
    label: str
    is_primary: bool
    confidence: float
    reasoning: str
    config: dict[str, str | int | float | bool]
    executes_as: str | None
    source: Literal["llm", "rules"]


class SelectionStagesOut(_Stored):
    """Per stage, the chosen techniques, the primary one first."""

    chunking: list[SelectedTechniqueOut] = Field(default_factory=list)
    retrieval: list[SelectedTechniqueOut] = Field(default_factory=list)
    reranking: list[SelectedTechniqueOut] = Field(default_factory=list)
    embedding: list[SelectedTechniqueOut] = Field(default_factory=list)


class SelectionWhyNotOut(_Stored):
    stage: str
    technique: str
    reason: str
    source: Literal["llm", "rules"]


class SelectionRejectedOut(_Stored):
    stage: str
    name: str
    reason: str


class AiSelectionOut(_Stored):
    """The model's choice of a pipeline (`selector_llm.select_pipeline`)."""

    source: Literal["llm", "fallback"]
    error: str | None = None
    provider: str | None = None
    model: str | None = None
    corpus_size: str | None = None
    priority: Priority | None = None
    budget: Budget | None = None
    stages: SelectionStagesOut = Field(default_factory=SelectionStagesOut)
    overall_confidence: float | None = None
    why_not: list[SelectionWhyNotOut] = Field(default_factory=list)
    rejected: list[SelectionRejectedOut] = Field(default_factory=list)
    adjustments: list[str] = Field(default_factory=list)
    # The corpus it was made for; differs from the analysis' own when the documents changed.
    corpus_fingerprint: str | None = None


class ProjectAnalysisOut(_Stored):
    """The latest analysis of the project's documents."""

    status: Literal["ok", "partial"]
    analyzed_at: str
    analyzed_count: int
    failed_count: int
    corpus_size: str
    corpus_fingerprint: str
    document_type: str
    content_signals: dict[str, float]
    profile_metrics: dict[str, Any] | None
    recommendation: RecommendationOut | RecommendationFailed
    recommended_config: RecommendedConfig
    choices: PipelineChoices | None
    ai_selection: AiSelectionOut | None = None


class AnalysisHistoryEntryOut(_Stored):
    """One AI analysis run."""

    analyzed_at: str
    corpus_fingerprint: str
    document_type: str
    provider: str | None
    model: str | None
    profile_source: Literal["llm", "fallback"]
    selection_source: Literal["llm", "fallback"]
    priority: Priority
    budget: Budget
    primaries: dict[str, str]  # stage -> technique id
    overall_confidence: float
    rejected_count: int


class ContentProfileOut(_Stored):
    """The latest corpus profile (`profiler_llm.ContentProfile`) and the history of the runs."""

    content_types: list[str]
    domain: str
    structure_level: str
    entity_density: str
    relationship_type: str
    expected_query_types: list[str]
    language_complexity: str
    has_formulas: bool
    has_code: bool
    has_tables: bool
    has_images_referenced: bool
    has_cross_references: bool
    key_observations: list[str]
    reasoning: str
    sample_queries: list[str]
    source: Literal["llm", "fallback"]
    analysis_history: list[AnalysisHistoryEntryOut]  # newest last


class ProjectDetail(ProjectOut):
    """Project plus its files (newest first)."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    files: list[ProjectFileOut] = Field(default_factory=list)
    corpus_config: dict[str, Any] = Field(default_factory=dict)
    analysis_result: ProjectAnalysisOut | None = None
    content_profile: ContentProfileOut | None = None
    # A stored analysis or profile predates these shapes and is left out: analyse again.
    analysis_outdated: bool = False
    # Files of the whole project that are still pending or processing.
    unprocessed_files: int = 0
    # From the chunk rows, so it is what is stored; `corpus_config.chunking` is what was last
    # asked for. More than one entry: the files were chunked differently.
    chunk_settings: list[ChunkSettingsOut] = Field(default_factory=list)
    # Whether the documents (ids and text) differ from those `analysis_result` read; null when
    # there is no analysis or it does not say what it read.
    analysis_documents_changed: bool | None = None
