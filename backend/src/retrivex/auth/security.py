"""Password hashing (argon2id) and session tokens (JWT, HS256)."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import anyio
import anyio.to_thread
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from retrivex.config import Settings

SESSION_COOKIE = "retrivex_session"
# A `Secure` cookie carries the prefix: a browser then accepts it only from this very host, so a
# sibling subdomain cannot plant one.
SECURE_SESSION_COOKIE = f"__Host-{SESSION_COOKIE}"


def cookie_is_secure(settings: Settings) -> bool:
    if settings.cookie_secure is not None:
        return settings.cookie_secure
    return settings.environment == "production"


def session_cookie_name(settings: Settings) -> str:
    """The one cookie name this server sets and reads."""
    return SECURE_SESSION_COOKIE if cookie_is_secure(settings) else SESSION_COOKIE


TOKEN_TTL = timedelta(days=7)
ALGORITHM = "HS256"

_hasher = PasswordHasher()
# Verified against when the account does not exist, so login timing does not reveal accounts.
_DUMMY_HASH = _hasher.hash("retrivex-dummy-password")


class TokenError(Exception):
    """The token is malformed, has a bad signature, or is otherwise unusable."""


class TokenExpiredError(TokenError):
    """The token was valid but has expired."""


@dataclass(frozen=True)
class TokenClaims:
    user_id: uuid.UUID
    expires_at: datetime


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Constant-ish time check; a missing hash still costs one verification."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


async def hash_password_in_thread(
    password: str, limiter: anyio.CapacityLimiter | None = None
) -> str:
    """Argon2 off the event loop; `limiter` caps how many run at once."""
    return await anyio.to_thread.run_sync(hash_password, password, limiter=limiter)


async def verify_password_in_thread(
    password: str, password_hash: str | None, limiter: anyio.CapacityLimiter | None = None
) -> bool:
    return await anyio.to_thread.run_sync(verify_password, password, password_hash, limiter=limiter)


def password_needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def create_token(settings: Settings, user_id: uuid.UUID, *, now: datetime | None = None) -> str:
    issued = now or datetime.now(UTC)
    claims = {
        "sub": str(user_id),
        "iat": int(issued.timestamp()),
        "exp": int((issued + TOKEN_TTL).timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, settings.secret_key.get_secret_value(), algorithm=ALGORITHM)


def decode_token(settings: Settings, token: str) -> TokenClaims:
    try:
        claims = jwt.decode(
            token,
            settings.secret_key.get_secret_value(),
            algorithms=[ALGORITHM],
            options={"require": ["sub", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenExpiredError("token expired") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("invalid token") from exc
    try:
        user_id = uuid.UUID(str(claims["sub"]))
    except ValueError as exc:
        raise TokenError("invalid subject") from exc
    return TokenClaims(user_id=user_id, expires_at=datetime.fromtimestamp(claims["exp"], UTC))
