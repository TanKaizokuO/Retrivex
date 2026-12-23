"""Local cross-encoder reranker (F-RRK-03, F-RRK-05): sentence-transformers `CrossEncoder`.
Only `KNOWN_MODELS` can be named.

Needs the `local` extra; without it constructing the reranker raises `RerankerUnavailable`
(reason `reranker_unavailable`, HTTP 400). Models load once per process and score on a worker
thread, so the event loop is never blocked. A scoring failure raises `RerankerFailed`: results are
never returned in input order dressed up as a ranking. `bge` is this reranker with the BGE model.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from typing import Any

import anyio.to_thread

from retrivex.providers.embeddings.local import sentence_transformers_installed
from retrivex.rerank.base import (
    RerankerFailed,
    RerankerInvalid,
    RerankerUnavailable,
    RerankResult,
    check_top_k,
    finish,
    sort_by_score,
)
from retrivex.retrieval.base import RetrievedChunk

DEFAULT_MODEL = "cross-encoder/ms-marco-MiniLM-L-12-v2"
BGE_MODEL = "BAAI/bge-reranker-base"
KNOWN_MODELS = (DEFAULT_MODEL, "cross-encoder/ms-marco-MiniLM-L-6-v2", BGE_MODEL)

_MODELS: dict[str, Any] = {}
_LOAD_LOCK = threading.Lock()


def _load_model(name: str) -> Any:
    """The `CrossEncoder` called `name`, loaded once per process."""
    with _LOAD_LOCK:
        model = _MODELS.get(name)
        if model is None:
            from sentence_transformers import CrossEncoder

            model = CrossEncoder(name)
            _MODELS[name] = model
        return model


class CrossEncoderReranker:
    def __init__(self, model: str | None = None, *, name: str = "cross_encoder") -> None:
        self.name = name
        self.model = model or (BGE_MODEL if name == "bge" else DEFAULT_MODEL)
        # Loading a model downloads it from Hugging Face: the caller may not choose just any.
        if self.model not in KNOWN_MODELS:
            raise RerankerInvalid(
                "invalid_parameters",
                f"'{name}' takes one of these models: {', '.join(KNOWN_MODELS)}",
                method=name,
                allowed=list(KNOWN_MODELS),
            )
        if not sentence_transformers_installed():
            raise RerankerUnavailable(
                f"The '{name}' reranker needs the `local` extra (uv sync --extra local)",
                cause="not_installed",
                method=name,
                model=self.model,
            )

    def _predict(self, query: str, texts: list[str]) -> list[float]:
        model = _load_model(self.model)
        raw = model.predict([(query, text) for text in texts], show_progress_bar=False)
        return [float(x) for x in raw]

    async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> RerankResult:
        check_top_k(top_k)
        implementation = f"cross_encoder:{self.model}"
        if not items:
            return RerankResult(
                items=[],
                implementation=implementation,
                score_kind="model",
                provider="local",
                model=self.model,
            )
        texts = [it.ranking_text for it in items]
        try:
            raw = await anyio.to_thread.run_sync(self._predict, query, texts)
        except (OSError, RuntimeError, ValueError, ImportError) as exc:
            raise RerankerFailed(
                f"The model '{self.model}' could not score the documents ({type(exc).__name__})",
                cause="model_load_or_predict_failed",
                model=self.model,
            ) from exc
        if len(raw) != len(items):
            raise RerankerFailed(
                f"The model '{self.model}' returned {len(raw)} scores for {len(items)} documents",
                cause="score_count_mismatch",
                model=self.model,
            )
        scores = {it.chunk_id: s for it, s in zip(items, raw, strict=True)}
        return RerankResult(
            items=finish(sort_by_score(items, scores), scores, top_k),
            implementation=implementation,
            score_kind="model",
            provider="local",
            model=self.model,
        )
