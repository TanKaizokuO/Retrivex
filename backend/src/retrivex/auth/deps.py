"""Auth dependencies and the ownership helper (non-owned resources are 404)."""

import uuid
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex import isolation
from retrivex.auth.security import (
    TokenError,
    TokenExpiredError,
    decode_token,
    session_cookie_name,
)
from retrivex.config import Settings
from retrivex.db.base import Base
from retrivex.db.models.user import User
from retrivex.db.session import get_session
from retrivex.errors import AppError, ErrorCode
from retrivex.providers.metering import set_meter
from retrivex.usage import RequestMeter


def _extract_token(request: Request) -> str | None:
    """Bearer header first, then the session cookie."""
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    name = session_cookie_name(request.app.state.settings)
    return request.cookies.get(name) or None


def _unauthenticated(message: str = "Authentication required") -> AppError:
    return AppError(
        ErrorCode.AUTHENTICATION_REQUIRED, message, headers={"WWW-Authenticate": "Bearer"}
    )


async def authenticate(request: Request, session: AsyncSession) -> User:
    """The signed-in user, or 401. Role and existence come from the database, not the token."""
    token = _extract_token(request)
    if token is None:
        raise _unauthenticated()
    settings: Settings = request.app.state.settings
    try:
        claims = decode_token(settings, token)
    except TokenExpiredError as exc:
        raise AppError(
            ErrorCode.TOKEN_EXPIRED, "Session expired", headers={"WWW-Authenticate": "Bearer"}
        ) from exc
    except TokenError as exc:
        raise _unauthenticated("Invalid authentication token") from exc
    user = await session.get(User, claims.user_id)
    if user is None:
        raise _unauthenticated("Invalid authentication token")
    return user


async def current_user(
    request: Request, session: Annotated[AsyncSession, Depends(get_session)]
) -> User:
    """`authenticate` as a dependency. Each paid model call made while serving the request counts
    against this user's minute and day."""
    user = await authenticate(request, session)
    state = request.app.state
    meter = RequestMeter(state.usage.meter(user.id), state.rate_limiter, user.id)
    request.state.model_meter = meter
    set_meter(meter)
    isolation.set_caller(user.id, wait_seconds=state.settings.compute_wait_seconds)
    return user


async def require_admin(user: Annotated[User, Depends(current_user)]) -> User:
    if not user.is_admin:
        raise AppError(ErrorCode.PERMISSION_DENIED, "Administrator role required")
    return user


CurrentUser = Annotated[User, Depends(current_user)]
AdminUser = Annotated[User, Depends(require_admin)]
DbSession = Annotated[AsyncSession, Depends(get_session)]


async def owned_or_404[T: Base](
    session: AsyncSession, model: type[T], resource_id: uuid.UUID, user: User, *, resource: str
) -> T:
    """Fetch `model` by id scoped to `user`; another user's row is indistinguishable from none."""
    cols = model.__table__.c  # every owned model has `id` and `owner_id` columns
    stmt = select(model).where(cols.id == resource_id, cols.owner_id == user.id)
    obj = (await session.execute(stmt)).scalar_one_or_none()
    if obj is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"{resource.capitalize()} not found",
            details={"resource": resource, "id": str(resource_id)},
        )
    return obj
