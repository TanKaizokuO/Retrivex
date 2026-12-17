"""Password hashing and session tokens. covers: X-AUTH-01"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from retrivex.auth.security import (
    TokenError,
    TokenExpiredError,
    create_token,
    decode_token,
    hash_password,
    verify_password,
)
from retrivex.config import Settings


def test_password_roundtrip() -> None:
    hashed = hash_password("correct horse")
    assert hashed.startswith("$argon2id$")
    assert verify_password("correct horse", hashed)
    assert not verify_password("wrong", hashed)
    assert not verify_password("anything", None)
    assert not verify_password("anything", "not-a-hash")


def test_token_roundtrip_and_expiry() -> None:
    settings = Settings()
    user_id = uuid.uuid4()
    claims = decode_token(settings, create_token(settings, user_id))
    assert claims.user_id == user_id
    assert claims.expires_at - datetime.now(UTC) > timedelta(days=6, hours=23)
    old = create_token(settings, user_id, now=datetime.now(UTC) - timedelta(days=8))
    with pytest.raises(TokenExpiredError):
        decode_token(settings, old)


def test_token_with_wrong_key_or_garbage_is_rejected() -> None:
    token = create_token(Settings(secret_key="a" * 40), uuid.uuid4())  # type: ignore[arg-type]
    with pytest.raises(TokenError):
        decode_token(Settings(secret_key="b" * 40), token)  # type: ignore[arg-type]
    with pytest.raises(TokenError):
        decode_token(Settings(), "garbage")
