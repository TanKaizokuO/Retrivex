"""Settings that must hold before the API faces the public (review section C)."""

import pytest
from pydantic import ValidationError

from retrivex.config import Settings
from retrivex.main import create_app
from retrivex.rerank.base import RerankerInvalid
from retrivex.rerank.cross_encoder import KNOWN_MODELS, CrossEncoderReranker

SECRET = "a-long-random-production-secret"
WARNING = "open registration with a paid model provider"


@pytest.mark.parametrize(
    "unsafe",
    [
        {"secret_key": "please-change-me-before-deploying"},
        {"secret_key": SECRET, "cors_origins": "*"},
    ],
)
def test_production_refuses_unsafe_values(unsafe: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        Settings(environment="production", **unsafe)


@pytest.mark.parametrize(
    ("registration", "key", "warned"),
    [(True, "sk-test", True), (False, "sk-test", False), (True, None, False)],
)
def test_open_registration_with_a_paid_provider_warns(
    registration: bool, key: str | None, warned: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    create_app(
        Settings(
            environment="production",
            secret_key=SECRET,
            allow_registration=registration,
            OPENAI_API_KEY=key,
        )
    )
    assert (WARNING in capsys.readouterr().out) is warned


def test_only_known_cross_encoder_models_can_be_named() -> None:
    with pytest.raises(RerankerInvalid) as caught:
        CrossEncoderReranker("someone/anything")
    assert caught.value.status_code == 400
    assert "cross-encoder/ms-marco-MiniLM-L-6-v2" in KNOWN_MODELS
