"""Dataset, synthetic-generation and sample-query schemas (X-BEN-01, X-BEN-02, F-PRJ-03)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from retrivex.bench.golden import GoldenItem, Text

DatasetSource = Literal["manual", "imported", "synthetic"]
MAX_ITEMS = 2000
MAX_SYNTH_ITEMS = 200


class DatasetCreate(BaseModel):
    """`project_id` ties the dataset to a project: evidence quotes are then resolved to spans in
    the extracted text of that project's documents (matched by original filename)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Text = Field(min_length=1, max_length=255)
    description: Text | None = None
    project_id: uuid.UUID | None = None
    items: list[GoldenItem] = Field(default_factory=list, max_length=MAX_ITEMS)


class DatasetUpdate(BaseModel):
    """All fields optional; `items` replaces the whole list."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Text | None = Field(default=None, min_length=1, max_length=255)
    description: Text | None = None
    items: list[GoldenItem] | None = Field(default=None, max_length=MAX_ITEMS)


class DatasetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID | None
    name: str
    description: str | None
    source: DatasetSource
    item_count: int = 0
    created_at: datetime
    updated_at: datetime


class UnresolvedEvidence(BaseModel):
    item_id: str
    quote_index: int


class DatasetDetail(DatasetOut):
    """`unresolved` lists the evidence quotes not found in the project's documents when the
    dataset was written (empty without a project)."""

    items: list[GoldenItem]
    unresolved: list[UnresolvedEvidence] = Field(default_factory=list)


class SynthesizeRequest(BaseModel):
    """`mode`: `auto` uses the language model when a real provider is configured and the offline
    generator otherwise; `llm` always calls the configured model (the offline `fake` model is
    labelled); `offline` never calls a model."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    n: int = Field(default=20, ge=1, le=MAX_SYNTH_ITEMS)
    mode: Literal["auto", "offline", "llm"] = "auto"
    name: Text | None = Field(default=None, min_length=1, max_length=255)


class SampleQuery(BaseModel):
    query: str
    source: Literal["ai_profile", "content_sample", "doc_type"]


class SampleQueriesOut(BaseModel):
    queries: list[SampleQuery]
