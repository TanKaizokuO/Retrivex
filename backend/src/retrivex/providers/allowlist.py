"""Which model ids a request may name. Only configured models can be spent on.

The offline providers stay open: with the fake LLM any model name is accepted (nothing is called),
and the hashed and local embedding models are always allowed.
"""

from retrivex.config import Settings
from retrivex.errors import AppError, ErrorCode
from retrivex.providers.embeddings import catalogue
from retrivex.providers.metering import is_paid


def real_llm_configured(settings: Settings) -> bool:
    key = settings.llm_api_key or settings.openai_api_key
    configured = settings.llm_base_url is not None or key is not None
    return settings.llm_provider != "fake" and configured


def allowed_llm_models(settings: Settings) -> list[str]:
    return list(dict.fromkeys([settings.llm_model, *settings.allowed_llm_models]))


def model_not_allowed(kind: str, model: str, allowed: list[str]) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        f"{kind} model '{model}' is not configured on this server",
        details={"reason": "model_not_allowed", "model": model, "allowed": allowed},
    )


def check_llm_model(settings: Settings, model: str | None) -> None:
    """422 for a model the operator did not configure, when a real LLM would be called."""
    if model is None or not real_llm_configured(settings):
        return
    allowed = allowed_llm_models(settings)
    if model not in allowed:
        raise model_not_allowed("LLM", model, allowed)


def _canonical(model_id: str) -> str:
    return catalogue.MODEL_ALIASES.get(model_id, model_id)


def check_embedding_model(settings: Settings, model_id: str | None) -> None:
    """422 for a hosted model that is neither the default nor listed. Unknown models and missing
    keys are left to `get_embedder`, which names those problems."""
    spec = catalogue.find_spec(_canonical(model_id or settings.default_embedding_model))
    if spec is None or not is_paid(spec.provider):
        return
    if not catalogue.availability(spec, settings)[0]:
        return
    names = [settings.default_embedding_model, *settings.allowed_embedding_models]
    allowed = list(dict.fromkeys(_canonical(n) for n in names))
    if spec.id not in allowed:
        raise model_not_allowed("Embedding", spec.id, allowed)
