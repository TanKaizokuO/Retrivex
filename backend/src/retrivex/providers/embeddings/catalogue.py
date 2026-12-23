"""Embedding model catalogue (spec F-EMB-06, B.3; decision D11).

Only models the factory can instantiate are listed (plus the offline `retrivex-hash-*` ones), so
no entry is a dead end. Prices come from one dated table and are marked `verified: false`; they
were not checked against the providers. Each entry also says whether it is `available` right now
(key set or extra installed, and a hosted model enabled by the operator). Spec-catalogue models
this build cannot instantiate are in `UNSUPPORTED_MODELS`: the factory rejects them with a clear
`unsupported` error.
"""

from dataclasses import asdict
from typing import Any

from retrivex.config import Settings, get_settings
from retrivex.providers.embeddings.base import EmbeddingModelSpec
from retrivex.providers.embeddings.local import sentence_transformers_installed
from retrivex.providers.metering import is_paid

PRICES_AS_OF = "2026-12"
PRICES_VERIFIED = False
NOT_LISTED_REASON = "not enabled on this server (RETRIVEX_ALLOWED_EMBEDDING_MODELS)"

MODEL_SPECS: tuple[EmbeddingModelSpec, ...] = (
    EmbeddingModelSpec(
        id="retrivex-hash-384",
        provider="retrivex",
        name="Retrivex hashed bag-of-words (384)",
        dimensions=384,
        max_tokens=8192,
        cost_per_million_tokens=None,
        quality_tier="baseline",
        speed_tier="fast",
        best_for=("offline", "tests", "demo"),
        supports_matryoshka=False,
        self_hostable=True,
        notes="Offline and deterministic; lexical overlap only, not semantic. Default embedder.",
    ),
    EmbeddingModelSpec(
        id="retrivex-hash-768",
        provider="retrivex",
        name="Retrivex hashed bag-of-words (768)",
        dimensions=768,
        max_tokens=8192,
        cost_per_million_tokens=None,
        quality_tier="baseline",
        speed_tier="fast",
        best_for=("offline", "tests", "demo"),
        supports_matryoshka=False,
        self_hostable=True,
        notes="Offline and deterministic; fewer hash collisions than the 384 variant.",
    ),
    EmbeddingModelSpec(
        id="text-embedding-3-small",
        provider="openai",
        name="text-embedding-3-small",
        dimensions=1536,
        max_tokens=8191,
        cost_per_million_tokens=0.02,
        quality_tier="standard",
        speed_tier="fast",
        best_for=("general", "low_cost"),
        supports_matryoshka=True,
        self_hostable=False,
        notes="Needs OPENAI_API_KEY.",
    ),
    EmbeddingModelSpec(
        id="text-embedding-3-large",
        provider="openai",
        name="text-embedding-3-large",
        dimensions=3072,
        max_tokens=8191,
        cost_per_million_tokens=0.13,
        quality_tier="premium",
        speed_tier="medium",
        best_for=("general", "high_accuracy"),
        supports_matryoshka=True,
        self_hostable=False,
        notes="Needs OPENAI_API_KEY. Over 2000 dimensions: exact scan, no ANN index (D16).",
    ),
    EmbeddingModelSpec(
        id="embed-english-v3.0",
        provider="cohere",
        name="embed-english-v3.0",
        dimensions=1024,
        max_tokens=512,
        cost_per_million_tokens=0.10,
        quality_tier="standard",
        speed_tier="medium",
        best_for=("english", "retrieval"),
        supports_matryoshka=False,
        self_hostable=False,
        notes="Needs COHERE_API_KEY. Queries use input type search_query.",
    ),
    EmbeddingModelSpec(
        id="embed-v4.0",
        provider="cohere",
        name="embed-v4.0",
        dimensions=1024,
        max_tokens=128000,
        cost_per_million_tokens=0.10,
        quality_tier="premium",
        speed_tier="medium",
        best_for=("long_documents", "multilingual"),
        supports_matryoshka=True,
        self_hostable=False,
        notes="Needs COHERE_API_KEY. Requested at 1024 dimensions (catalogue B.3).",
    ),
    EmbeddingModelSpec(
        id="all-MiniLM-L6-v2",
        provider="local",
        name="all-MiniLM-L6-v2",
        dimensions=384,
        max_tokens=256,
        cost_per_million_tokens=None,
        quality_tier="standard",
        speed_tier="fast",
        best_for=("general", "offline"),
        supports_matryoshka=False,
        self_hostable=True,
        notes="Needs the `local` extra; weights download on first use.",
    ),
    EmbeddingModelSpec(
        id="BAAI/bge-small-en-v1.5",
        provider="local",
        name="BAAI/bge-small-en-v1.5",
        dimensions=384,
        max_tokens=512,
        cost_per_million_tokens=None,
        quality_tier="standard",
        speed_tier="fast",
        best_for=("english", "retrieval", "offline"),
        supports_matryoshka=False,
        self_hostable=True,
        notes="Needs the `local` extra; weights download on first use.",
    ),
)

# Alternative spellings accepted by the factory.
MODEL_ALIASES: dict[str, str] = {"embed-v4": "embed-v4.0"}

# Spec-catalogue models this build cannot instantiate: model id -> provider.
UNSUPPORTED_MODELS: dict[str, str] = {
    "voyage-3-large": "voyage",
    "bge-m3": "baai",
    "jina-embeddings-v3": "jina",
    "nomic-embed-text-v1.5": "nomic",
}

_BY_ID = {spec.id: spec for spec in MODEL_SPECS}


def find_spec(model_id: str) -> EmbeddingModelSpec | None:
    """The spec for an instantiable model id, or None."""
    return _BY_ID.get(model_id)


def canonical(model_id: str) -> str:
    """The catalogue id for `model_id`, which may be an alias."""
    return MODEL_ALIASES.get(model_id, model_id)


def listed_models(settings: Settings) -> list[str]:
    """The models the operator enabled: the default and the allowed ones, aliases resolved."""
    names = [settings.default_embedding_model, *settings.allowed_embedding_models]
    return list(dict.fromkeys(canonical(name) for name in names))


def is_listed(spec: EmbeddingModelSpec, settings: Settings) -> bool:
    """Whether a request may name this model: any free one, or a hosted one the operator enabled.

    Kept apart from `availability`, so a model with a key that is not enabled is still refused
    (`providers.allowlist`) and still priced (`services.call_estimates`).
    """
    return not is_paid(spec.provider) or spec.id in listed_models(settings)


def availability(spec: EmbeddingModelSpec, settings: Settings) -> tuple[bool, str | None]:
    """(available now, reason when not), computed from the environment."""
    if spec.provider == "openai" and settings.openai_api_key is None:
        return False, "OPENAI_API_KEY is not set"
    if spec.provider == "cohere" and settings.cohere_api_key is None:
        return False, "COHERE_API_KEY is not set"
    if spec.provider == "local" and not sentence_transformers_installed():
        return False, "the `local` extra (sentence-transformers) is not installed"
    return True, None


def list_catalogue(settings: Settings | None = None) -> list[dict[str, Any]]:
    """Catalogue entries as plain dicts with `requires_key`, `available` and price provenance.

    `available` means usable by a request here: a missing key or extra is named first, then a
    hosted model the operator has not enabled.
    """
    cfg = settings or get_settings()
    entries: list[dict[str, Any]] = []
    for spec in MODEL_SPECS:
        available, reason = availability(spec, cfg)
        if available and not is_listed(spec, cfg):
            available, reason = False, NOT_LISTED_REASON
        entry = asdict(spec)
        entry["best_for"] = list(spec.best_for)
        entry.update(
            instantiable=True,
            requires_key=spec.provider in ("openai", "cohere"),
            available=available,
            unavailable_reason=reason,
            price_verified=PRICES_VERIFIED,
            price_as_of=PRICES_AS_OF,
        )
        entries.append(entry)
    return entries
