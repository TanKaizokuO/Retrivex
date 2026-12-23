"""Only configured models can be called, and paid work is estimated (review section C)."""

from itertools import product
from typing import Any

import pytest

from retrivex.config import Settings
from retrivex.errors import AppError
from retrivex.providers.allowlist import check_embedding_model, check_llm_model
from retrivex.providers.embeddings import catalogue
from retrivex.providers.llm.base import BaseLLM, Message, get_llm
from retrivex.providers.llm.fake import FakeLLM
from retrivex.rerank import registry
from retrivex.rerank.base import model_calls

REAL = Settings(llm_base_url="http://llm.invalid/v1", allowed_llm_models="small, big")


def test_real_llm_takes_only_configured_models() -> None:
    for model in (None, "gpt-4o-mini", "small", "big"):
        check_llm_model(REAL, model)
    with pytest.raises(AppError) as caught:
        check_llm_model(REAL, "huge")
    assert caught.value.status_code == 422


async def test_the_client_itself_refuses_before_sending() -> None:
    llm = get_llm(REAL)
    assert isinstance(llm, BaseLLM)
    with pytest.raises(AppError) as caught:
        await llm.complete([Message("user", "hi")], model="huge")
    assert caught.value.details["reason"] == "model_not_allowed"


def test_fake_llm_and_offline_embedders_stay_open() -> None:
    offline = Settings(llm_provider="fake")
    check_llm_model(offline, "anything")
    check_embedding_model(offline, "retrivex-hash-768")


def test_hosted_embedder_must_be_the_default_or_listed() -> None:
    keyed = Settings(OPENAI_API_KEY="sk-test", default_embedding_model="text-embedding-3-small")
    check_embedding_model(keyed, "text-embedding-3-small")
    with pytest.raises(AppError):
        check_embedding_model(keyed, "text-embedding-3-large")
    listed = keyed.model_copy(update={"allowed_embedding_models": ["text-embedding-3-large"]})
    check_embedding_model(listed, "text-embedding-3-large")


DEFAULTS = ["retrivex-hash-384", "text-embedding-3-small", "embed-v4"]
LISTS = [[], ["text-embedding-3-large"], ["embed-v4"], ["embed-v4.0", "embed-english-v3.0"]]
KEYS = [(None, None), ("sk-test", None), (None, "co-test"), ("sk-test", "co-test")]


@pytest.mark.parametrize(("keys", "default", "listed"), list(product(KEYS, DEFAULTS, LISTS)))
def test_catalogue_and_allowlist_agree(
    keys: tuple[str | None, str | None], default: str, listed: list[str]
) -> None:
    settings = Settings(
        _env_file=None,
        OPENAI_API_KEY=keys[0],
        COHERE_API_KEY=keys[1],
        default_embedding_model=default,
        allowed_embedding_models=listed,
    )
    keyed = {"openai": keys[0] is not None, "cohere": keys[1] is not None}
    for entry in catalogue.list_catalogue(settings):
        if not keyed.get(entry["provider"], False):
            continue  # not a hosted model with a key
        try:
            check_embedding_model(settings, entry["id"])
        except AppError as exc:
            assert exc.status_code == 422
            assert exc.details["reason"] == "model_not_allowed"
            assert entry["available"] is False, entry["id"]
        else:
            assert entry["available"] is True, entry["id"]


class _Paid(FakeLLM):
    provider = "stub-paid"


@pytest.mark.parametrize(
    ("method", "parameters", "expected"),
    [
        ("llm_pointwise", {}, 40),
        ("llm_listwise", {}, 7),
        ("bm25", {}, 0),
        ("lost_in_middle", {"pre_reranker": "llm_pointwise"}, 40),
    ],
)
def test_rerank_calls(method: str, parameters: dict[str, Any], expected: int) -> None:
    context = registry.BuildContext(settings=Settings(), llm=_Paid())
    assert model_calls(registry.build(method, None, parameters, context), 40) == expected
    free = registry.BuildContext(settings=Settings(), llm=FakeLLM())
    assert model_calls(registry.build(method, None, parameters, free), 40) == 0
