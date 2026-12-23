"""How many paid model calls a request is about to make, for the per-minute limit and to refuse
work that cannot fit in the daily cap. Everything is 0 with the offline providers. The daily cap
is charged call by call (`usage`), so these only need to be about right.
"""

import math

from retrivex.chunking.base import ChunkConfig
from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.evaluation.metrics import MAX_CLAIMS, split_sentences
from retrivex.providers.allowlist import real_llm_configured
from retrivex.providers.embeddings import catalogue
from retrivex.providers.llm.base import LLM
from retrivex.providers.metering import is_paid
from retrivex.rerank import registry as rerank_registry
from retrivex.rerank.base import model_calls
from retrivex.schemas.evaluate import EvaluateItem
from retrivex.services import chunking_service, query_service
from retrivex.services.query_service import QueryParams

# Claims assumed for a generated answer or reference answer that is not known yet.
UNSEEN_CLAIMS = 3


def paid_llm(settings: Settings, llm: LLM | None = None) -> int:
    """1 when a language-model call would cost, else 0."""
    if llm is not None:
        return int(is_paid(llm.provider))
    return int(real_llm_configured(settings))


def paid_embedding(settings: Settings, model_id: str | None) -> int:
    name = model_id or settings.default_embedding_model
    spec = catalogue.find_spec(catalogue.MODEL_ALIASES.get(name, name))
    if spec is None or not is_paid(spec.provider):
        return 0
    return int(catalogue.availability(spec, settings)[0])


def anything_paid(settings: Settings, llm: LLM | None = None) -> bool:
    hosted_keys = settings.openai_api_key is not None or settings.cohere_api_key is not None
    return bool(paid_llm(settings, llm)) or hosted_keys


def rerank_calls(
    settings: Settings,
    llm: LLM | None,
    method: str,
    model: str | None,
    parameters: dict[str, object],
    candidates: int,
) -> int:
    """Builds the reranker, so a request that cannot run fails here with its usual error."""
    if not anything_paid(settings, llm):
        return 0
    context = rerank_registry.BuildContext(settings=settings, llm=llm)
    reranker = rerank_registry.build(method, model, parameters, context)
    return model_calls(reranker, candidates)


def query_calls(settings: Settings, llm: LLM | None, project: Project, params: QueryParams) -> int:
    if not anything_paid(settings, llm):
        return 0
    model_id = chunking_service.resolve_embedding_model(project, params.embedding_model, settings)
    embed = paid_embedding(settings, model_id)
    _, augmentation, base = query_service.plan_method(params.method, params.augmentation)
    calls = embed
    if augmentation is not None:
        calls += paid_llm(settings, llm) + embed
    if base == "sentence_window" or "sentence_window" in (params.children or ()):
        calls += embed
    if params.rerank is not None:
        calls += rerank_calls(
            settings,
            llm,
            params.rerank.method,
            params.rerank.model,
            params.rerank.parameters,
            params.top_k,
        )
    return calls


def metric_calls(
    settings: Settings,
    llm: LLM | None,
    names: list[str],
    items: list[EvaluateItem],
    embedding_model: str | None,
) -> int:
    """A claim metric is one extraction and one check per claim (about one per sentence);
    answer relevancy embeds the question and the answer."""
    claim_call, embed = paid_llm(settings, llm), paid_embedding(settings, embedding_model)
    total = 0
    for item in items:
        for name, text in (("faithfulness", item.answer), ("context_recall", item.ground_truth)):
            if name in names and text and text.strip():
                total += claim_call * (1 + min(MAX_CLAIMS, len(split_sentences(text))))
        if "answer_relevancy" in names and item.answer.strip():
            total += 2 * embed
    return total


def preview_calls(settings: Settings, text: str, config: ChunkConfig) -> int:
    calls = 0
    if config.method == "contextual":  # one context per chunk
        step = max(config.chunk_size - config.overlap, 1)
        calls += paid_llm(settings) * math.ceil(len(text) / step)
    if "semantic" in (config.method, config.base_method):
        calls += paid_embedding(settings, None) * math.ceil(len(text) / 5000)
    return calls
