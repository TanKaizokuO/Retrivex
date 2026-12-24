"""Sweep specification (BUILD_PLAN P17): the axes of a benchmark sweep and the config ids.

A sweep is the cross product of chunkers x embedding models x retrievers x rerankers. The spec is
a JSON file (`bench/sweeps/*.json`) validated here; nothing in this module touches the network,
the database or a provider.
"""

import hashlib
import itertools
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from retrivex.chunking.base import ChunkConfig
from retrivex.retrieval.base import DEFAULT_FETCH_K, candidate_pool

SCHEMA_VERSION = 1
DEFAULT_K_VALUES = (1, 3, 5, 10)
DEFAULT_EMBEDDING_MODEL = "retrivex-hash-384"
NO_RERANKER = "none"
MAX_K = 100
# Retriever parameters the sweep passes on to `RetrievalRequest` (the API's own names).
RETRIEVER_PARAMS = frozenset(
    {"alpha", "mmr_lambda", "fetch_k", "window", "parent_size", "rrf_k", "variants", "base_method"}
)


class SweepError(ValueError):
    """A sweep spec or run that cannot proceed; the message names the problem, never any text."""


def _fmt(value: Any) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


class RetrieverSpec(BaseModel):
    """A retrieval strategy (registry name) with request parameters."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _from_string(cls, data: Any) -> Any:
        return {"name": data} if isinstance(data, str) else data

    @field_validator("params")
    @classmethod
    def _known_params(cls, params: dict[str, Any]) -> dict[str, Any]:
        unknown = sorted(set(params) - RETRIEVER_PARAMS)
        if unknown:
            raise ValueError(
                f"unknown retriever parameters {unknown}; known {sorted(RETRIEVER_PARAMS)}"
            )
        return params

    @property
    def label(self) -> str:
        if not self.params:
            return self.name
        short = {"alpha": "a", "mmr_lambda": "lambda", "fetch_k": "fetch"}
        inner = ",".join(f"{short.get(k, k)}={_fmt(v)}" for k, v in sorted(self.params.items()))
        return f"{self.name}({inner})"


class RerankerSpec(BaseModel):
    """A reranker (registry name) or `none`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = NO_RERANKER
    model: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _from_string(cls, data: Any) -> Any:
        if data is None:
            return {"name": NO_RERANKER}
        return {"name": data} if isinstance(data, str) else data

    @property
    def enabled(self) -> bool:
        return self.name != NO_RERANKER

    @property
    def label(self) -> str:
        return self.name


# Methods whose label shows the overlap (the others are named by their size alone).
OVERLAP_LABELLED = frozenset({"fixed", "recursive", "contextual"})


def chunker_label(config: ChunkConfig) -> str:
    """`recursive-512/50`, `sentence-512`, `contextual(recursive)-512/50`."""
    method = f"contextual({config.base_method})" if config.method == "contextual" else config.method
    label = f"{method}-{config.chunk_size}"
    if config.method in OVERLAP_LABELLED:
        label += f"/{config.overlap}"
    return label


@dataclass(frozen=True)
class SweepConfig:
    """One cell of the sweep."""

    chunker: ChunkConfig
    embedding_model: str
    retriever: RetrieverSpec
    reranker: RerankerSpec

    @property
    def label(self) -> str:
        return (
            f"{chunker_label(self.chunker)} · {self.embedding_model} · "
            f"{self.retriever.label} · {self.reranker.label}"
        )

    @property
    def config_id(self) -> str:
        """A short hash of the canonical cell (stable across runs and machines)."""
        payload = json.dumps(
            {
                "chunker": self.chunker.model_dump(mode="json"),
                "embedding_model": self.embedding_model,
                "retriever": self.retriever.model_dump(mode="json"),
                "reranker": self.reranker.model_dump(mode="json"),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:8]

    @property
    def id(self) -> str:
        return self.config_id


class SweepSpec(BaseModel):
    """The axes of a sweep.

    `groups` restricts the golden items to those groups (None = all); `documents` restricts the
    corpus to those filenames (None = all) and drops golden items whose document is left out.
    `seed` fixes the chunk ids (which break score ties), so a sweep is reproducible per seed.
    `candidates` is how many chunks a reranker receives. Every cell retrieves with the same
    `breadth` (at least `fetch_k`), reranked or not; a retriever's own `fetch_k` parameter may
    raise it for that retriever's cells and must not be below it.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = "sweep"
    chunkers: list[ChunkConfig] = Field(min_length=1)
    embedding_models: list[str] = Field(
        default_factory=lambda: [DEFAULT_EMBEDDING_MODEL], min_length=1
    )
    retrievers: list[RetrieverSpec] = Field(min_length=1)
    rerankers: list[RerankerSpec] = Field(default_factory=lambda: [RerankerSpec()], min_length=1)
    k_values: list[int] = Field(default_factory=lambda: list(DEFAULT_K_VALUES), min_length=1)
    recall_ks: list[int] = Field(default_factory=list)  # extra `recall@k` metrics (besides @5)
    groups: list[str] | None = None
    documents: list[str] | None = None
    seed: int = 42
    candidates: int = Field(default=20, ge=1, le=MAX_K)
    fetch_k: int = Field(default=DEFAULT_FETCH_K, ge=1, le=200)

    @field_validator("k_values", "recall_ks")
    @classmethod
    def _k_values(cls, values: list[int]) -> list[int]:
        if any(not 1 <= k <= MAX_K for k in values):
            raise ValueError(f"k values must be 1-{MAX_K}")
        return sorted(set(values))

    @model_validator(mode="after")
    def _distinct_cells(self) -> Self:
        ids = [c.config_id for c in self.configs()]
        if len(ids) != len(set(ids)):
            raise ValueError("the sweep contains duplicate configurations")
        return self

    @model_validator(mode="after")
    def _reranker_candidates(self) -> Self:
        if any(r.enabled for r in self.rerankers) and self.candidates < self.depth:
            raise ValueError(
                f"candidates must be at least {self.depth}, the depth of this sweep: a reranker "
                "cannot return more chunks than it is given"
            )
        return self

    @model_validator(mode="after")
    def _retriever_breadth(self) -> Self:
        for retriever in self.retrievers:
            value = retriever.params.get("fetch_k", self.breadth)
            if not isinstance(value, int) or value < self.breadth:
                raise ValueError(
                    f"{retriever.name}: fetch_k must be at least {self.breadth}, the breadth of "
                    "this sweep (a smaller one would be raised to it)"
                )
        return self

    @property
    def depth(self) -> int:
        """How many ranked chunks each query keeps (at least 10 for MRR@10 and nDCG@10)."""
        return max([10, *self.k_values, *self.recall_ks])

    @property
    def breadth(self) -> int:
        """The `fetch_k` of every cell: the candidate pool of the longest ranking any cell of
        this sweep asks for (`depth` without a reranker, `candidates` with one)."""
        return candidate_pool(max(self.depth, self.candidates), self.fetch_k)

    def configs(self) -> Iterator[SweepConfig]:
        """Every cell, with the chunker and model as the outer loops so chunking, embedding and
        index building are shared by the cells below them."""
        for chunker, model in itertools.product(self.chunkers, self.embedding_models):
            for retriever, reranker in itertools.product(self.retrievers, self.rerankers):
                yield SweepConfig(chunker, model, retriever, reranker)

    @property
    def size(self) -> int:
        return (
            len(self.chunkers)
            * len(self.embedding_models)
            * len(self.retrievers)
            * len(self.rerankers)
        )


def load_sweep(path: Path) -> SweepSpec:
    """Read a sweep JSON file. A missing file names the path (F-EVL-10 scenario 1)."""
    if not path.is_file():
        raise SweepError(f"sweep file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return SweepSpec.model_validate(data)
    except json.JSONDecodeError as exc:
        raise SweepError(f"sweep file {path} is not valid JSON: line {exc.lineno}") from exc
    except ValueError as exc:  # pydantic ValidationError
        raise SweepError(f"sweep file {path} is invalid: {exc}") from exc
