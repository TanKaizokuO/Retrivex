"""Analysis and profiler schemas (F-ANL-02 .. F-ANL-05, F-SUG-01, F-SUG-02)."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from retrivex.analysis.profile import MAX_PROFILE_CHARS
from retrivex.schemas.common import Budget as Budget
from retrivex.schemas.common import Priority as Priority
from retrivex.schemas.recommend import (
    PipelineChoices,
    RecommendationBrief,
    RecommendationFailed,
    RecommendationOut,
)

AnalysisStatus = Literal["ok", "partial", "failed"]


class ClassificationOut(BaseModel):
    doc_type: str
    confidence: float
    source: str  # keyword | nli | signals | default | corpus_vote
    rule: str
    matched: list[str]
    nli_error: str | None = None


class RecommendedConfig(BaseModel):
    chunking_method: str
    chunk_size: int
    chunk_overlap: int
    embedding_model: str
    confidence: float
    rule_id: str


class StructureOut(BaseModel):
    has_headings: bool
    has_tables: bool
    has_code_blocks: bool
    hierarchy_depth: int
    avg_paragraph_length: float


class DensityOut(BaseModel):
    avg_sentence_length: float
    vocabulary_richness: float
    technical_term_density: float


class _FileResult(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    filename: str
    status: Literal["ok", "failed"]
    error: str | None = None
    document_type: str | None = None
    confidence_score: float | None = None
    classification: ClassificationOut | None = None
    reasoning: str | None = None
    recommended_config: RecommendedConfig | None = None
    content_signals: dict[str, float] = Field(default_factory=dict)
    structure: StructureOut | None = None
    density: DensityOut | None = None
    choices: PipelineChoices | None = None


class FileAnalysis(_FileResult):
    """One file. `status` is `failed` (with `error`) when it has no usable text."""

    pipeline_recommendation: RecommendationOut | RecommendationFailed | None = None


class CorpusFile(_FileResult):
    """One file of a corpus result, with its recommendation cut to status and confidence."""

    pipeline_recommendation: RecommendationBrief | None = None


class CorpusAnalysis(BaseModel):
    """A set of files or a project. `files` has one entry per file (per ZIP entry)."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    status: AnalysisStatus
    error: str | None = None
    project_id: uuid.UUID | None = None
    file_count: int
    analyzed_count: int
    failed_count: int
    corpus_size: str
    priority: Priority
    budget: Budget
    analyzed_at: str
    corpus_fingerprint: str | None = None
    document_type: str | None = None
    confidence_score: float | None = None
    classification: ClassificationOut | None = None
    reasoning: str | None = None
    recommended_config: RecommendedConfig | None = None
    content_signals: dict[str, float] = Field(default_factory=dict)
    structure: StructureOut | None = None
    density: DensityOut | None = None
    pipeline_recommendation: RecommendationOut | RecommendationFailed | None = None
    choices: PipelineChoices | None = None
    files: list[CorpusFile]


class ProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_PROFILE_CHARS)
    doc_type: str | None = Field(default=None, max_length=50)


class ProfileOut(BaseModel):
    doc_type: str
    doc_type_confidence: float | None
    doc_type_source: str  # caller | keyword | nli | signals | default
    total_chars: int
    total_words: int
    avg_sentence_length: float
    total_paragraphs: int
    avg_paragraph_length: float
    vocabulary_diversity: float
    heading_count: int
    table_count: int
    code_block_count: int
    list_count: int
    has_complex_structure: bool
    content_density: float
    repetition_score: float
    language_complexity: Literal["simple", "moderate", "complex"]
    top_topics: list[str]
    content_signals: dict[str, float]


class AiAnalyzeRequest(BaseModel):
    """`model` is the language model to ask; priority and budget default to the project's last
    analysis."""

    model_config = ConfigDict(extra="forbid")

    model: str | None = Field(default=None, min_length=1, max_length=100)
    priority: Priority | None = None
    budget: Budget | None = None
