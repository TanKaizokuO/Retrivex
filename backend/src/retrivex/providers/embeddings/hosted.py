"""Hosted embedders: OpenAI and Cohere over httpx (batched, 30 s timeout, 3 retries)."""

import asyncio
from typing import Any

from retrivex.providers.embeddings.base import EmbeddingModelSpec, batched
from retrivex.providers.errors import ProviderError
from retrivex.providers.http import (
    DEFAULT_BACKOFF_SECONDS,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
    Sleep,
    post_json,
)
from retrivex.providers.metering import charge_model_calls

OPENAI_EMBEDDINGS_URL = "https://api.openai.com/v1/embeddings"
COHERE_EMBED_URL = "https://api.cohere.com/v2/embed"
OPENAI_BATCH_SIZE = 2048  # provider limit on inputs per request
COHERE_BATCH_SIZE = 96  # provider limit on texts per request
COHERE_V4_OUTPUT_DIM = 1024


class _HostedEmbedder:
    provider: str
    batch_size: int

    def __init__(
        self,
        spec: EmbeddingModelSpec,
        *,
        api_key: str,
        base_url: str,
        batch_size: int,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        retries: int = DEFAULT_RETRIES,
        backoff: float = DEFAULT_BACKOFF_SECONDS,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.model_id = spec.id
        self.dim = spec.dimensions
        self.max_tokens = spec.max_tokens
        self.price_per_million_tokens = spec.cost_per_million_tokens or 0.0
        self.batch_size = batch_size
        self._api_key = api_key
        self._url = base_url
        self._timeout = timeout
        self._retries = retries
        self._backoff = backoff
        self._sleep = sleep

    async def _post(self, payload: dict[str, Any], batch_index: int) -> dict[str, Any]:
        await charge_model_calls()  # one paid request per batch
        return await post_json(
            self._url,
            provider=self.provider,
            headers={"Authorization": f"Bearer {self._api_key}"},
            payload=payload,
            timeout=self._timeout,
            retries=self._retries,
            backoff=self._backoff,
            sleep=self._sleep,
            batch_index=batch_index,
        )

    def _check(self, vectors: list[list[float]], expected: int, batch_index: int) -> None:
        if len(vectors) != expected or any(len(v) != self.dim for v in vectors):
            raise ProviderError(
                f"{self.provider} returned {len(vectors)} vectors for {expected} inputs "
                f"or a dimension other than {self.dim}",
                provider=self.provider,
                reason="invalid_response",
                batch_index=batch_index,
            )


class OpenAIEmbedder(_HostedEmbedder):
    """OpenAI `/v1/embeddings`. One request per batch; results are re-ordered by `index`."""

    provider = "openai"

    def __init__(
        self,
        spec: EmbeddingModelSpec,
        *,
        api_key: str,
        base_url: str = OPENAI_EMBEDDINGS_URL,
        batch_size: int = OPENAI_BATCH_SIZE,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        retries: int = DEFAULT_RETRIES,
        backoff: float = DEFAULT_BACKOFF_SECONDS,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        super().__init__(
            spec,
            api_key=api_key,
            base_url=base_url,
            batch_size=batch_size,
            timeout=timeout,
            retries=retries,
            backoff=backoff,
            sleep=sleep,
        )

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for index, batch in enumerate(batched(texts, self.batch_size)):
            body = await self._post({"model": self.model_id, "input": list(batch)}, index)
            data = body.get("data")
            if not isinstance(data, list):
                raise ProviderError(
                    "openai response has no 'data' list",
                    provider=self.provider,
                    reason="invalid_response",
                    batch_index=index,
                )
            ordered = sorted(data, key=lambda row: int(row.get("index", 0)))
            vectors = [[float(x) for x in row["embedding"]] for row in ordered]
            self._check(vectors, len(batch), index)
            out.extend(vectors)
        return out

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._embed(texts)

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed([text]))[0]


class CohereEmbedder(_HostedEmbedder):
    """Cohere `/v2/embed`. Documents use `search_document`, queries `search_query`."""

    provider = "cohere"

    def __init__(
        self,
        spec: EmbeddingModelSpec,
        *,
        api_key: str,
        base_url: str = COHERE_EMBED_URL,
        batch_size: int = COHERE_BATCH_SIZE,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        retries: int = DEFAULT_RETRIES,
        backoff: float = DEFAULT_BACKOFF_SECONDS,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        super().__init__(
            spec,
            api_key=api_key,
            base_url=base_url,
            batch_size=batch_size,
            timeout=timeout,
            retries=retries,
            backoff=backoff,
            sleep=sleep,
        )

    async def _embed(self, texts: list[str], input_type: str) -> list[list[float]]:
        out: list[list[float]] = []
        for index, batch in enumerate(batched(texts, self.batch_size)):
            payload: dict[str, Any] = {
                "model": self.model_id,
                "texts": list(batch),
                "input_type": input_type,
                "embedding_types": ["float"],
            }
            if self.model_id == "embed-v4.0":
                payload["output_dimension"] = COHERE_V4_OUTPUT_DIM
            body = await self._post(payload, index)
            embeddings = body.get("embeddings")
            rows = embeddings.get("float") if isinstance(embeddings, dict) else None
            if not isinstance(rows, list):
                raise ProviderError(
                    "cohere response has no 'embeddings.float' list",
                    provider=self.provider,
                    reason="invalid_response",
                    batch_index=index,
                )
            vectors = [[float(x) for x in row] for row in rows]
            self._check(vectors, len(batch), index)
            out.extend(vectors)
        return out

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._embed(texts, "search_document")

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed([text], "search_query"))[0]
