"""Liveness and readiness probes (F-PRJ-12)."""

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex import __version__
from retrivex.config import Settings
from retrivex.db.session import get_session

router = APIRouter(tags=["health"])
logger = logging.getLogger("retrivex.health")


class LiveResponse(BaseModel):
    status: Literal["ok"]
    version: str
    environment: str


class ReadyResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    environment: str
    database: Literal["connected", "disconnected"]


@router.get("/health", response_model=LiveResponse)
async def health(request: Request) -> LiveResponse:
    """Liveness: the process is up. Does not touch the database."""
    settings: Settings = request.app.state.settings
    return LiveResponse(status="ok", version=__version__, environment=settings.environment)


@router.get(
    "/health/ready", response_model=ReadyResponse, responses={503: {"model": ReadyResponse}}
)
async def ready(request: Request, session: AsyncSession = Depends(get_session)) -> JSONResponse:
    """Readiness: run a real `SELECT 1`; 503 with `database: disconnected` when it fails."""
    settings: Settings = request.app.state.settings
    try:
        async with asyncio.timeout(settings.readiness_timeout_seconds):
            result = await session.execute(text("SELECT 1"))
            ok = result.scalar_one() == 1
    except (SQLAlchemyError, OSError, TimeoutError) as exc:
        logger.warning("readiness probe failed", extra={"error_type": type(exc).__name__})
        ok = False
    body = ReadyResponse(
        status="ok" if ok else "degraded",
        version=__version__,
        environment=settings.environment,
        database="connected" if ok else "disconnected",
    )
    return JSONResponse(status_code=200 if ok else 503, content=body.model_dump())
