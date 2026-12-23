"""Prose explanation of a recommendation (F-SUG-05): the model's, or the rule text with the
reason why the model's is not there."""

import logging
from collections.abc import Mapping
from typing import Any

from retrivex.providers.errors import ProviderError, ProviderUnavailable
from retrivex.providers.llm.base import LLM, LLMTask
from retrivex.recommend.prompts import build_explain_messages

logger = logging.getLogger(__name__)

EXPLAIN_TEMPERATURE = 0.5
EXPLAIN_MAX_TOKENS = 512


def rule_text(recommendation: Mapping[str, Any]) -> str:
    reasoning = str(recommendation.get("reasoning") or "").strip()
    if reasoning:
        return reasoning
    reranker = recommendation["reranker"]
    reranked = "no reranker" if reranker == "none" else f"the {reranker} reranker"
    return (
        f"{recommendation['chunking_method']} chunking "
        f"({recommendation['chunk_size']} characters, "
        f"{recommendation['chunk_overlap']} overlap) with "
        f"{recommendation['retrieval_strategy']} retrieval and {reranked}."
    )


async def explain(
    llm: LLM | None,
    profile: Mapping[str, Any],
    recommendation: Mapping[str, Any],
    *,
    llm_error: str | None = None,
) -> dict[str, Any]:
    """`{explanation, source: llm|rules, reason, provider, model}`; `reason` is None for `llm`."""

    def rules(reason: str) -> dict[str, Any]:
        return {
            "explanation": rule_text(recommendation),
            "source": "rules",
            "reason": reason,
            "provider": None,
            "model": None,
        }

    if llm is None:
        return rules(llm_error or "not_configured")
    try:
        result = await llm.complete(
            build_explain_messages(profile, recommendation),
            task=LLMTask.EXPLAIN_RECOMMENDATION,
            temperature=EXPLAIN_TEMPERATURE,
            max_tokens=EXPLAIN_MAX_TOKENS,
        )
    except (ProviderError, ProviderUnavailable) as exc:
        reason = str(getattr(exc, "reason", None) or "provider_error")
        logger.warning("llm explanation failed", extra={"error": reason})
        return rules(reason)
    return {
        "explanation": result.text.strip(),
        "source": "llm",
        "reason": None,
        "provider": result.provider,
        "model": result.model,
    }
