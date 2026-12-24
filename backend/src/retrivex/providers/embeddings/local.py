"""Local sentence-transformers embedders. Needs the `local` extra; otherwise `ProviderUnavailable`.

A model reads at most its ``max_seq_length`` tokens of a text and ignores the rest;
`count_truncated` says how many texts that happens to.

Models are loaded once per process and encoded on a worker thread so the event loop is not blocked.
Vectors are L2-normalised (cosine-ready). Some models want an instruction in front of a search
query (never in front of a passage): `embed_query` adds it.
"""

import copy
import importlib.util
import threading
from typing import Any

import anyio.to_thread

from retrivex.providers.embeddings.base import EmbeddingModelSpec
from retrivex.providers.errors import REASON_NOT_INSTALLED, ProviderError, ProviderUnavailable

# Model name -> the query instruction its model card asks for in short-query-to-passage search.
QUERY_INSTRUCTIONS = {
    "BAAI/bge-small-en-v1.5": "Represent this sentence for searching relevant passages: ",
}

_MODELS: dict[str, Any] = {}
_LOAD_LOCK = threading.Lock()
_COUNT_LOCK = threading.Lock()
# A copy of each model's tokenizer for counting: counting turns truncation off, which on the
# model's own tokenizer would reach an encode running at the same time.
_COUNTERS: dict[str, Any] = {}


def sentence_transformers_installed() -> bool:
    """Whether the `local` extra is importable (checked without importing torch)."""
    try:
        return importlib.util.find_spec("sentence_transformers") is not None
    except (ImportError, ValueError):
        return False


def _load_model(name: str) -> Any:
    """Load (once per process) and cache the sentence-transformers model `name`."""
    with _LOAD_LOCK:
        model = _MODELS.get(name)
        if model is None:
            from sentence_transformers import SentenceTransformer

            model = SentenceTransformer(name)
            _MODELS[name] = model
        return model


class LocalEmbedder:
    provider = "local"
    batch_size = 64
    price_per_million_tokens = 0.0

    def __init__(self, spec: EmbeddingModelSpec) -> None:
        if not sentence_transformers_installed():
            raise ProviderUnavailable(
                f"Model '{spec.id}' needs the `local` extra (uv sync --extra local)",
                reason=REASON_NOT_INSTALLED,
                model=spec.id,
            )
        self.model_id = spec.id
        self.dim = spec.dimensions
        self.max_tokens = spec.max_tokens
        self._name = spec.name
        self.query_instruction = QUERY_INSTRUCTIONS.get(spec.name, "")

    def _encode(self, texts: list[str]) -> list[list[float]]:
        model = _load_model(self._name)
        vectors = model.encode(
            texts,
            batch_size=self.batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        return [[float(x) for x in row] for row in vectors]

    def _count_truncated(self, texts: list[str]) -> int:
        model = _load_model(self._name)
        limit = model.max_seq_length or self.max_tokens
        with _COUNT_LOCK:
            tokenizer = _COUNTERS.get(self._name)
            if tokenizer is None:
                tokenizer = _COUNTERS[self._name] = copy.deepcopy(model.tokenizer)
            ids = tokenizer(texts, truncation=False, padding=False, verbose=False)["input_ids"]
        return sum(len(tokens) > limit for tokens in ids)

    async def count_truncated(self, texts: list[str]) -> int:
        """How many of `texts` are longer than the model reads."""
        if not texts:
            return 0
        try:
            return await anyio.to_thread.run_sync(self._count_truncated, texts)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ProviderError(
                f"local model '{self.model_id}' could not count tokens ({type(exc).__name__})",
                provider=self.provider,
                reason="model_load_or_encode_failed",
            ) from exc

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            return await anyio.to_thread.run_sync(self._encode, texts)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ProviderError(
                f"local model '{self.model_id}' failed ({type(exc).__name__})",
                provider=self.provider,
                reason="model_load_or_encode_failed",
            ) from exc

    async def embed_query(self, text: str) -> list[float]:
        return (await self.embed_documents([self.query_instruction + text]))[0]
