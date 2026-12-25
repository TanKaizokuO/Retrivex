"""Offline, deterministic embedder (`retrivex-hash-384` / `retrivex-hash-768`).

Lowercase word tokens, light suffix stripping, unigrams + bigrams, signed feature hashing with
blake2b, sublinear term frequency, L2 normalisation. The same text gives the same vector on every
run and machine. It is lexical, not semantic: related texts share words. Every result that uses it
is labelled with provider `retrivex`.

Its words are ASCII `[a-z0-9]+` only, unlike BM25's (`retrieval.tokens`): accented letters split a
word and text in other scripts gives no token at all, so it cannot tell such texts apart. Changing
that would change stored vectors under the same model id, so it is left as it is.
"""

import asyncio
import hashlib
import itertools
import math
import re
from collections import Counter

import numpy as np

HASH_PROVIDER = "retrivex"
HASH_MAX_TOKENS = 8192
BIGRAM_WEIGHT = 0.5
EMPTY_TOKEN = "\x00empty"  # empty/symbol-only text still maps to a unit vector
# Characters hashed between two turns of the event loop: a few milliseconds of work.
SLICE_CHARS = 32_768

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_SUFFIXES = ("ing", "ed", "es", "s")


def stem(token: str) -> str:
    """Strip one common English suffix (keeps at least 3 characters of stem)."""
    for suffix in _SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            if suffix == "s" and token.endswith("ss"):
                return token
            return token[: -len(suffix)]
    return token


def tokenize(text: str) -> list[str]:
    """Lowercase word tokens with light suffix stripping."""
    return [stem(tok) for tok in _TOKEN_RE.findall(text.lower())]


def _bucket(feature: str, dim: int) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    value = int.from_bytes(digest, "big")
    return value % dim, 1.0 if (value >> 63) & 1 else -1.0


def hash_embed(text: str, dim: int) -> list[float]:
    """The unit-norm hashed bag of unigrams and bigrams for `text`."""
    tokens = tokenize(text) or [EMPTY_TOKEN]
    counts: Counter[str] = Counter(tokens)
    weights: dict[str, float] = {tok: 1.0 + math.log(n) for tok, n in counts.items()}
    bigrams = Counter(f"{a} {b}" for a, b in itertools.pairwise(tokens))
    for bigram, n in bigrams.items():
        weights[bigram] = BIGRAM_WEIGHT * (1.0 + math.log(n))
    vec = np.zeros(dim, dtype=np.float64)
    for feature, weight in weights.items():
        index, sign = _bucket(feature, dim)
        vec[index] += sign * weight
    norm = float(np.linalg.norm(vec))
    if norm == 0.0:  # signed buckets cancelled exactly; fall back to the empty-text vector
        index, sign = _bucket(EMPTY_TOKEN, dim)
        vec[index] = sign
        norm = 1.0
    return (vec / norm).tolist()


class HashEmbedder:
    """`Embedder` over `hash_embed`. Free, offline and deterministic."""

    provider = HASH_PROVIDER
    max_tokens = HASH_MAX_TOKENS
    batch_size = 512
    price_per_million_tokens = 0.0

    def __init__(self, model_id: str, dim: int) -> None:
        self.model_id = model_id
        self.dim = dim

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Hashing is pure Python on the event loop, so a large batch lets the loop serve other
        requests after every `SLICE_CHARS` characters."""
        vectors: list[list[float]] = []
        hashed = 0
        for text in texts:
            if hashed >= SLICE_CHARS:
                await asyncio.sleep(0.001)
                hashed = 0
            vectors.append(hash_embed(text, self.dim))
            hashed += len(text)
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        return hash_embed(text, self.dim)
