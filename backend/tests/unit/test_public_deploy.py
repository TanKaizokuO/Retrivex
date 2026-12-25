"""Settings that must hold before the API faces the public (review section C)."""

import pytest
from fastapi import Response
from pydantic import ValidationError

from retrivex.auth.routes import _set_cookie
from retrivex.auth.security import session_cookie_name
from retrivex.config import Settings
from retrivex.demo import DEFAULT_DEMO_PASSWORD, DEMO_EMAIL, demo_login_refused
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


@pytest.mark.parametrize(
    ("environment", "allowed", "email", "password", "refused"),
    [
        ("production", False, DEMO_EMAIL, DEFAULT_DEMO_PASSWORD, True),
        ("production", True, DEMO_EMAIL, DEFAULT_DEMO_PASSWORD, False),
        ("development", False, DEMO_EMAIL, DEFAULT_DEMO_PASSWORD, False),
        ("production", False, DEMO_EMAIL, "a-password-of-its-own", False),
        ("production", False, "someone@example.com", DEFAULT_DEMO_PASSWORD, False),
    ],
)
def test_the_published_demo_login_is_refused_in_production(
    environment: str, allowed: bool, email: str, password: str, refused: bool
) -> None:
    settings = Settings(environment=environment, secret_key=SECRET, allow_demo_credentials=allowed)
    assert demo_login_refused(settings, email, password) is refused


def test_demo_data_and_demo_logins_are_off_unless_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("RETRIVEX_SEED_DEMO", "RETRIVEX_ALLOW_DEMO_CREDENTIALS"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.seed_demo is False
    assert settings.allow_demo_credentials is False


@pytest.mark.parametrize(("allowed", "warned"), [(True, True), (False, False)])
def test_allowing_demo_credentials_in_production_warns(
    allowed: bool, warned: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    create_app(
        Settings(environment="production", secret_key=SECRET, allow_demo_credentials=allowed)
    )
    assert ("RETRIVEX_ALLOW_DEMO_CREDENTIALS" in capsys.readouterr().out) is warned


@pytest.mark.parametrize(
    ("environment", "cookie_secure", "secure"),
    [
        ("production", None, True),
        ("production", "", True),  # the empty line of `.env.example`
        ("development", None, False),
        ("test", None, False),
        ("development", True, True),
        ("production", False, False),
    ],
)
def test_a_secure_session_cookie_has_the_host_prefix(
    environment: str, cookie_secure: bool | str | None, secure: bool
) -> None:
    settings = Settings(environment=environment, secret_key=SECRET, cookie_secure=cookie_secure)
    response = Response()
    _set_cookie(response, settings, "token")
    cookie = response.headers["set-cookie"]
    name = "__Host-retrivex_session" if secure else "retrivex_session"
    assert session_cookie_name(settings) == name
    assert cookie.startswith(f"{name}=token;")
    # What a browser requires of the prefix: Secure, Path=/ and no Domain.
    assert ("; Secure" in cookie) is secure
    assert "; Path=/" in cookie
    assert "domain" not in cookie.lower()
