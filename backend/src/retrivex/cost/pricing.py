"""The one dated price table (D11, PQ-23). Pure: no FastAPI or DB imports.

Prices are USD per 1,000,000 tokens, copied from the spec's reference catalogue. They are dated
(`PRICES_AS_OF`) and flagged `verified=False`: they were not checked against the providers, and
every response that carries a price carries that flag. Local, hash and fake models cost 0.
An unknown model is never priced at zero: lookups raise `UnknownModelError` (HTTP 422).
"""

from dataclasses import dataclass
from typing import Any, Literal

PRICES_AS_OF = "2026-12-01"
PRICES_VERIFIED = False
CURRENCY = "USD"
CHARS_PER_TOKEN = 4  # character to token conversion used by every estimate (documented)
RERANK_PRICE_PER_QUERY = 0.001  # $1.00 per 1,000 searches, applied to every reranker type

# Embedding models: USD per 1M tokens. 0.0 marks free (self-hosted, hash) models.
EMBEDDING_PRICES: dict[str, float] = {
    "retrivex-hash-384": 0.0,
    "retrivex-hash-768": 0.0,
    "text-embedding-3-small": 0.02,
    "text-embedding-3-large": 0.13,
    "embed-english-v3.0": 0.10,
    "embed-v4.0": 0.10,
    "voyage-3-large": 0.06,
    "jina-embeddings-v3": 0.018,
    "all-MiniLM-L6-v2": 0.0,
    "BAAI/bge-small-en-v1.5": 0.0,
    "bge-m3": 0.0,
    "nomic-embed-text-v1.5": 0.0,
}

# Spellings accepted for a priced model (the spec calls embed-v4.0 "cohere-embed-v4").
EMBEDDING_ALIASES: dict[str, str] = {"embed-v4": "embed-v4.0", "cohere-embed-v4": "embed-v4.0"}

# Chat models: (input, output) USD per 1M tokens.
CHAT_PRICES: dict[str, tuple[float, float]] = {
    "fake": (0.0, 0.0),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "claude-3-haiku": (0.25, 1.25),
    "claude-3-sonnet": (3.00, 15.00),
}

ModelKind = Literal["embedding", "llm"]


class UnknownModelError(ValueError):
    """A model that is not in the price table. Rendered as 422, never priced at zero."""

    def __init__(self, kind: ModelKind, model: str, known: list[str]) -> None:
        super().__init__(f"unknown {kind} model {model!r}: it has no entry in the price table")
        self.kind = kind
        self.model = model
        self.known = known


@dataclass(frozen=True)
class ChatPrice:
    input_per_million: float
    output_per_million: float


def embedding_price(model: str) -> float:
    """USD per 1M tokens for an embedding model; `UnknownModelError` when it is not priced."""
    name = EMBEDDING_ALIASES.get(model, model)
    price = EMBEDDING_PRICES.get(name)
    if price is None:
        raise UnknownModelError("embedding", model, sorted(EMBEDDING_PRICES))
    return price


def chat_price(model: str) -> ChatPrice:
    """Input and output USD per 1M tokens for an LLM; `UnknownModelError` when not priced."""
    price = CHAT_PRICES.get(model)
    if price is None:
        raise UnknownModelError("llm", model, sorted(CHAT_PRICES))
    return ChatPrice(input_per_million=price[0], output_per_million=price[1])


def pricing_catalogue() -> dict[str, Any]:
    """The `GET /cost/pricing` body: both tables, the rerank price and the date stamp."""
    return {
        "currency": CURRENCY,
        "unit": "USD per 1,000,000 tokens",
        "prices_as_of": PRICES_AS_OF,
        "verified": PRICES_VERIFIED,
        "chars_per_token": CHARS_PER_TOKEN,
        "embedding_models": [
            {"model": name, "price_per_million_tokens": price, "free": price == 0.0}
            for name, price in EMBEDDING_PRICES.items()
        ],
        "llm_models": [
            {
                "model": name,
                "input_per_million_tokens": inp,
                "output_per_million_tokens": out,
                "free": inp == 0.0 and out == 0.0,
            }
            for name, (inp, out) in CHAT_PRICES.items()
        ],
        "rerank": {
            "price_per_query": RERANK_PRICE_PER_QUERY,
            "price_per_1000_searches": RERANK_PRICE_PER_QUERY * 1000,
            "note": "A Cohere rate, used for hosted rerank APIs and when an estimate only says "
            "that there is a reranker. Pipeline and recommendation estimates price by method: "
            "offline rerankers cost 0 and LLM rerankers their model's tokens.",
        },
    }
