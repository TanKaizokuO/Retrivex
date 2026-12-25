"""Preset request and response schemas (F-PRE-02, F-PRE-03)."""

import uuid
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from retrivex.pipeline.limits import MAX_BODY_BYTES, Oversize, config_values, json_size
from retrivex.pipeline.schema import RerankerConfig, StoredModel, StrictModel, too_large
from retrivex.presets.graph import ExpectedMetrics, PresetCategory, PresetConfiguration
from retrivex.schemas.pipelines import ValidationOut

Item = Annotated[str, Field(min_length=1, max_length=200)]
Items = Annotated[list[Item], Field(max_length=30)]


def _check_body(data: Any, key: str) -> None:
    """The size caps of a body that holds a preset configuration under `key`."""
    if not isinstance(data, dict):
        return
    configuration = data.get(key)
    if isinstance(configuration, dict):
        too_large(config_values(configuration.get("retriever"), configuration.get("reranker")))
    if json_size(data, MAX_BODY_BYTES) > MAX_BODY_BYTES:
        too_large(Oversize("body", MAX_BODY_BYTES, "the request body"))


class PresetSummaryOut(BaseModel):
    """`builtin_key` is null for a preset that is not builtin. `expected_metrics` is an estimate
    from the product spec (`measured` is always false): never show it as a result."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    builtin_key: str | None
    name: str
    category: PresetCategory
    description: str | None
    tags: list[str]
    use_cases: list[str]
    thumbnail_url: str | None
    expected_metrics: ExpectedMetrics | None

    @field_validator("expected_metrics", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        return value or None


class RecommendedModelOut(BaseModel):
    """`reason`: why it cannot be used on this server (null when it can)."""

    model: str
    available: bool
    reason: str | None


class RecommendedRerankerOut(StoredModel):
    config: RerankerConfig
    available: bool
    reason: str | None


class RecommendedOut(BaseModel):
    """The real-model choice. `use_recommended` applies the embedder and the reranker;
    `llm_model` is for display and is never applied."""

    embedding_model: RecommendedModelOut | None
    reranker: RecommendedRerankerOut | None
    llm_model: RecommendedModelOut | None


class PresetOut(PresetSummaryOut, StoredModel):
    """`limitations`: what the preset's name or the product spec promises and this build does not
    do. `edited`: an admin changed it, so seeding no longer updates it."""

    document_types: list[str]
    configuration: PresetConfiguration
    recommended: RecommendedOut
    limitations: list[str]
    is_public: bool
    edited: bool


class PresetUpdate(StrictModel):
    """An admin's edit of a builtin. Only what is sent changes; only `description` can be
    cleared with null. `configuration` replaces the whole configuration."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    tags: Items | None = None
    use_cases: Items | None = None
    document_types: Items | None = None
    configuration: PresetConfiguration | None = None
    is_public: bool | None = None

    @classmethod
    def check_size(cls, data: Any) -> None:
        _check_body(data, "configuration")

    @model_validator(mode="after")
    def _not_null(self) -> Self:
        for name in self.model_fields_set - {"description"}:
            if getattr(self, name) is None:
                raise PydanticCustomError("null_value", f"{name} cannot be null")
        return self


class PresetApply(StrictModel):
    """`config_override` replaces the preset's whole configuration (no merge). `use_recommended`
    cannot be sent with it: which one wins would be unclear."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    pipeline_name: str | None = Field(default=None, min_length=1, max_length=255)
    project_id: uuid.UUID | None = None
    config_override: PresetConfiguration | None = None
    use_recommended: bool = False

    @classmethod
    def check_size(cls, data: Any) -> None:
        _check_body(data, "config_override")

    @model_validator(mode="after")
    def _one_configuration(self) -> Self:
        if self.use_recommended and self.config_override is not None:
            raise PydanticCustomError(
                "conflicting_fields", "send config_override or use_recommended, not both"
            )
        return self


class PresetApplied(BaseModel):
    """The draft is saved even when `validation.valid` is false."""

    message: str
    pipeline_id: uuid.UUID
    pipeline_name: str
    validation: ValidationOut


class PresetSeedOut(BaseModel):
    message: str
    inserted: int
    updated: int
    unchanged: int
    failed_files: list[str]
