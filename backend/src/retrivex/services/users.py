"""User creation shared by the register endpoint and the CLI."""

import re

import anyio
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.auth.security import hash_password_in_thread
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128


def normalize_email(email: str) -> str:
    return email.strip().lower()


def validate_credentials(email: str, password: str) -> None:
    """Raise a 422-style AppError for a malformed email or a weak/overlong password."""
    if len(email) > 320 or not EMAIL_PATTERN.match(email):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Invalid email address")
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"Password must be {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters",
        )


async def get_user_by_email(session: AsyncSession, email: str) -> User | None:
    stmt = select(User).where(User.email == normalize_email(email))
    return (await session.execute(stmt)).scalar_one_or_none()


def _email_taken() -> AppError:
    return AppError(ErrorCode.ALREADY_EXISTS, "An account with this email already exists")


async def create_user(
    session: AsyncSession,
    email: str,
    password: str,
    *,
    role: str = "user",
    hash_limiter: anyio.CapacityLimiter | None = None,
) -> User:
    """Create and commit a user; 409 when the email is taken."""
    email = normalize_email(email)
    validate_credentials(email, password)
    if await get_user_by_email(session, email) is not None:
        raise _email_taken()
    await session.commit()  # give the connection back while hashing
    password_hash = await hash_password_in_thread(password, hash_limiter)
    user = User(email=email, password_hash=password_hash, role=role)
    session.add(user)
    try:
        await session.commit()
    except IntegrityError as exc:  # another request registered the address since the check
        await session.rollback()
        if getattr(exc.orig, "sqlstate", None) != "23505":  # unique_violation
            raise
        raise _email_taken() from None
    return user
