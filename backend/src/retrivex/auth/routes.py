"""Auth endpoints under /api/v1/auth (X-AUTH-01)."""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from retrivex.auth.deps import CurrentUser, DbSession
from retrivex.auth.security import (
    TOKEN_TTL,
    cookie_is_secure,
    create_token,
    hash_password_in_thread,
    password_needs_rehash,
    session_cookie_name,
    verify_password_in_thread,
)
from retrivex.config import Settings
from retrivex.db.models.user import User
from retrivex.demo import demo_login_refused
from retrivex.errors import AppError, ErrorCode
from retrivex.schemas.common import MessageOut
from retrivex.services.users import create_user, get_user_by_email, normalize_email

router = APIRouter(prefix="/auth", tags=["auth"])


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=320)
    password: str = Field(max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    role: Literal["user", "admin"]
    created_at: datetime


class LoginOut(BaseModel):
    user: UserOut
    access_token: str
    token_type: Literal["bearer"] = "bearer"


def _set_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        session_cookie_name(settings),
        token,
        max_age=int(TOKEN_TTL.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=cookie_is_secure(settings),
        path="/",
    )


@router.post("/register", response_model=UserOut, status_code=201)
async def register(body: Credentials, request: Request, session: DbSession) -> User:
    """Create an account (role `user`). Disabled with RETRIVEX_ALLOW_REGISTRATION=false."""
    settings: Settings = request.app.state.settings
    if not settings.allow_registration:
        raise AppError(ErrorCode.PERMISSION_DENIED, "Registration is disabled")
    request.app.state.auth_throttle.check_register(request)
    return await create_user(
        session, body.email, body.password, hash_limiter=request.app.state.hash_limiter
    )


@router.post("/login", response_model=LoginOut)
async def login(
    body: Credentials, request: Request, response: Response, session: DbSession
) -> LoginOut:
    """Verify credentials, set the httpOnly `retrivex_session` cookie and return the token too."""
    settings: Settings = request.app.state.settings
    request.app.state.auth_throttle.check_login(request, normalize_email(body.email))
    limiter = request.app.state.hash_limiter
    user = await get_user_by_email(session, body.email)
    await session.commit()  # give the connection back while hashing
    stored = user.password_hash if user else None
    verified = await verify_password_in_thread(body.password, stored, limiter)
    # Checked after the hash, so a refused demo login takes as long as any wrong password.
    if not verified or user is None or demo_login_refused(settings, user.email, body.password):
        raise AppError(
            ErrorCode.INVALID_CREDENTIALS,
            "Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if password_needs_rehash(user.password_hash):
        user.password_hash = await hash_password_in_thread(body.password, limiter)
        await session.commit()
    token = create_token(settings, user.id)
    _set_cookie(response, settings, token)
    return LoginOut(user=UserOut.model_validate(user), access_token=token)


@router.post("/logout", response_model=MessageOut)
async def logout(request: Request, response: Response) -> MessageOut:
    """Clear the session cookie. Tokens are stateless: a copied Bearer token lives until expiry."""
    settings: Settings = request.app.state.settings
    # A browser ignores the removal of a `__Host-` cookie that is not itself `Secure`.
    response.delete_cookie(
        session_cookie_name(settings),
        path="/",
        secure=cookie_is_secure(settings),
        httponly=True,
        samesite="lax",
    )
    return MessageOut(message="Logged out")


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser) -> User:
    return user
