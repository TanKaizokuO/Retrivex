"""The part of a recommendation a pipeline can use, and its short form (X-CT-01).

Pure: no FastAPI or database imports. Both functions take ``engine.Recommendation.as_dict()`` or
the ``{status: "failed", error}`` that an analysis keeps instead of one.
"""

from collections.abc import Mapping
from typing import Any

from retrivex.recommend.engine import COST_AUGMENTATIONS as API_AUGMENTATIONS
from retrivex.recommend.vocabulary import NONE_RERANKER


def choices_from(recommendation: Mapping[str, Any]) -> dict[str, Any] | None:
    """The four primary picks, or None when the recommendation failed.

    ``reranking`` is None when no reranker was picked. ``retrieval.augmentation`` is the first
    augmentation the query API can run, in the API's name for it, and None when the strategy is
    itself one of them.
    """
    if recommendation.get("status") != "ok":
        return None
    stages = recommendation["stages"]
    chunking = stages["chunking"]["primary"]["params"]
    strategy = stages["retrieval"]["primary"]["params"]["strategy"]
    augmentation = None
    if strategy not in (*API_AUGMENTATIONS, *API_AUGMENTATIONS.values()):
        augmentation = next(
            (
                API_AUGMENTATIONS[a["id"]]
                for a in stages["retrieval"]["augmentations"]
                if a["id"] in API_AUGMENTATIONS
            ),
            None,
        )
    rerank = stages["reranking"]["primary"]["params"]
    return {
        "chunking": {key: chunking[key] for key in ("method", "chunk_size", "overlap")},
        "retrieval": {"strategy": strategy, "augmentation": augmentation},
        "reranking": None
        if rerank["method"] == NONE_RERANKER
        else {"method": rerank["method"], "parameters": dict(rerank.get("parameters", {}))},
        "embedding_model": stages["embedding"]["primary"]["id"],
    }


def brief(recommendation: Mapping[str, Any]) -> dict[str, Any]:
    """``{status, error, confidence}``: what a corpus result says about one of its files."""
    return {
        "status": recommendation["status"],
        "error": recommendation.get("error"),
        "confidence": (recommendation.get("confidence") or {}).get("overall"),
    }
