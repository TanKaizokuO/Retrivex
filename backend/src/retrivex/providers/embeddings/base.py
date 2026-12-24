"""The `Embedder` protocol, the model spec record and the `get_embedder` factory."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from retrivex.config import Settings, get_settings
from retrivex.providers.errors import (
    REASON_MISSING_KEY,
    REASON_NOT_INSTALLED,
    REASON_UNKNOWN_MODEL,
    REASON_UNSUPPORTED,
    ProviderUnavailable,
)

EmbeddingProvider = Literal["retrivex", "openai", "cohere", "local"]
QualityTier = Literal["baseline", "standard", "premium"]
SpeedTier = Literal["fast", "medium", "slow"]


@runtime_checkable
class Embedder(Protocol):
    """Turns text into fixed-size vectors. Document and query embedding are separate calls
    because some providers (Cohere) need a different input type for each."""

    model_id: str
    provider: str
    dim: int
    max_tokens: int
    batch_size: int
    price_per_million_tokens: float  # 0.0 for models that run on this machine

    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


@runtime_checkable
class TruncatingEmbedder(Embedder, Protocol):
    """An embedder that reads only the first `max_tokens` of a longer text, without saying so."""

    async def count_truncated(self, texts: list[str]) -> int: ...


@dataclass(frozen=True)
class EmbeddingModelSpec:
    """One instantiable embedding model (an entry of the catalogue, spec F-EMB-06)."""

    id: str
    provider: EmbeddingProvider
    name: str
    dimensions: int
    max_tokens: int
    cost_per_million_tokens: float | None  # None for self-hosted models
    quality_tier: QualityTier
    speed_tier: SpeedTier
    best_for: tuple[str, ...]
    supports_matryoshka: bool
    self_hostable: bool
    notes: str


def batched[T](items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    """Consecutive slices of at most `size` items."""
    if size <= 0:
        raise ValueError("batch size must be positive")
    for start in range(0, len(items), size):
        yield items[start : start + size]


def get_embedder(model_id: str, settings: Settings | None = None) -> Embedder:
    """Build the embedder for `model_id`.

    Raises `ProviderUnavailable` (reason `unknown_model`, `unsupported`, `missing_api_key` or
    `not_installed`). There is no fallback to another provider or model.
    """
    from retrivex.providers.embeddings import catalogue

    cfg = settings or get_settings()
    canonical = catalogue.MODEL_ALIASES.get(model_id, model_id)
    spec = catalogue.find_spec(canonical)
    if spec is None:
        unsupported_provider = catalogue.UNSUPPORTED_MODELS.get(model_id)
        if unsupported_provider is not None:
            raise ProviderUnavailable(
                f"Embedding model '{model_id}' (provider '{unsupported_provider}') is not "
                "supported by this build",
                reason=REASON_UNSUPPORTED,
                model=model_id,
            )
        raise ProviderUnavailable(
            f"Unknown embedding model '{model_id}'", reason=REASON_UNKNOWN_MODEL, model=model_id
        )

    if spec.provider == "retrivex":
        from retrivex.providers.embeddings.hash import HashEmbedder

        return HashEmbedder(spec.id, spec.dimensions)
    if spec.provider == "openai":
        from retrivex.providers.embeddings.hosted import OpenAIEmbedder

        key = cfg.openai_api_key
        if key is None:
            raise ProviderUnavailable(
                f"Model '{spec.id}' needs OPENAI_API_KEY, which is not set",
                reason=REASON_MISSING_KEY,
                model=spec.id,
            )
        return OpenAIEmbedder(spec, api_key=key.get_secret_value())
    if spec.provider == "cohere":
        from retrivex.providers.embeddings.hosted import CohereEmbedder

        key = cfg.cohere_api_key
        if key is None:
            raise ProviderUnavailable(
                f"Model '{spec.id}' needs COHERE_API_KEY, which is not set",
                reason=REASON_MISSING_KEY,
                model=spec.id,
            )
        return CohereEmbedder(spec, api_key=key.get_secret_value())
    if spec.provider == "local":
        from retrivex.providers.embeddings.local import LocalEmbedder

        return LocalEmbedder(spec)
    raise ProviderUnavailable(  # pragma: no cover - guarded by the Literal type
        f"Embedding provider '{spec.provider}' is not installed",
        reason=REASON_NOT_INSTALLED,
        model=spec.id,
    )
