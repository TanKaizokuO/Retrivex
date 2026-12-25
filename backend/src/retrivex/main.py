"""FastAPI application factory."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from retrivex import __version__
from retrivex.analysis import service as _analysis_service  # noqa: F401  registers project.analyze
from retrivex.api import (
    analyze,
    bench,
    chunks,
    cost,
    datasets,
    documents,
    embeddings,
    evaluate,
    evaluations,
    export,
    guide,
    health,
    pipelines,
    presets,
    preview,
    projects,
    query,
    recommend,
    rerank,
    suggest,
)
from retrivex.auth import routes as auth_routes
from retrivex.auth.throttle import AuthThrottle
from retrivex.body_limit import BodyLimitMiddleware
from retrivex.compute import ComputeLimitError
from retrivex.config import Settings, get_settings
from retrivex.db.session import create_engine, create_sessionmaker, create_unpooled_engine
from retrivex.errors import (
    ErrorCode,
    error_response,
    install_error_handlers,
    unhandled_error_response,
)
from retrivex.ingest import processing as _processing  # noqa: F401  registers document.process
from retrivex.jobs import routes as job_routes
from retrivex.jobs.worker import Worker
from retrivex.logging import REQUEST_ID_HEADER, RequestLoggingMiddleware, configure_logging
from retrivex.presets import service as preset_service
from retrivex.providers.llm.base import OPENAI_KEY_WITHHELD, openai_key_withheld
from retrivex.ratelimit import SlidingWindowLimiter
from retrivex.services import ai_analyze as _ai_analyze  # noqa: F401  registers project.ai_analyze
from retrivex.services import chunking_service as _chunking_service  # noqa: F401  registers project.chunk
from retrivex.services import dataset_service as _dataset_service  # noqa: F401  registers dataset.synthesize
from retrivex.services import evaluation_runs as _evaluation_runs  # noqa: F401  registers evaluation.run, benchmark.run
from retrivex.services import pipeline_service as _pipeline_service  # noqa: F401  registers pipeline.run, pipeline.execute
from retrivex.services import validate as _validate  # noqa: F401  registers project.validate
from retrivex.services.call_estimates import anything_paid
from retrivex.usage import UsageLedger

API_PREFIX = "/api/v1"
logger = logging.getLogger(__name__)


def _warn_about_open_spending(settings: Settings) -> None:
    if settings.allow_registration and anything_paid(settings):
        logger.warning(
            "open registration with a paid model provider: anyone who can reach this API can "
            "create accounts and spend up to %d model calls per account per day; set "
            "RETRIVEX_ALLOW_REGISTRATION=false for a public deployment",
            settings.daily_model_call_cap,
        )


async def _handle_compute_limit(request: Request, exc: Exception) -> Response:
    """A text too slow or too big to analyse (`errors.py` is vendored into exports, so it does
    not know `compute`)."""
    return error_response(
        422, ErrorCode.VALIDATION_ERROR, str(exc), details={"reason": "analysis_limit"}
    )


def _warn_about_credentials(settings: Settings) -> None:
    if settings.environment == "production" and settings.allow_demo_credentials:
        logger.warning(
            "RETRIVEX_ALLOW_DEMO_CREDENTIALS is on in production: anyone can sign in as the demo "
            "user with its published password"
        )
    if openai_key_withheld(settings):
        logger.warning(OPENAI_KEY_WITHHELD)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the API application."""
    settings = settings or get_settings()
    configure_logging(settings.debug)
    _warn_about_open_spending(settings)
    _warn_about_credentials(settings)
    engine = create_engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings.seed_presets:
            await preset_service.seed_at_startup(app.state.sessionmaker)
        worker: Worker | None = None
        if settings.run_worker:
            worker = Worker(app.state.sessionmaker, settings, ledger=app.state.usage)
            app.state.worker = worker
            worker.start()  # requeues stale jobs on its first maintenance pass
        try:
            yield
        finally:
            if worker is not None:
                await worker.stop()
            await engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = create_sessionmaker(engine)
    app.state.rate_limiter = SlidingWindowLimiter(settings.rate_limit_per_minute)
    app.state.usage = UsageLedger(
        create_sessionmaker(create_unpooled_engine(settings)), settings.daily_model_call_cap
    )
    app.state.auth_throttle = AuthThrottle(settings)
    app.state.hash_limiter = anyio.CapacityLimiter(settings.password_hash_concurrency)
    app.state.upload_slots = {}  # user id -> uploads in flight in this process

    install_error_handlers(app)
    app.add_exception_handler(ComputeLimitError, _handle_compute_limit)
    app.add_middleware(BodyLimitMiddleware)  # added first so that it is innermost
    app.add_middleware(RequestLoggingMiddleware, on_unhandled=unhandled_error_response)
    # Added last so that it is outermost: CORS headers also reach error responses.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[REQUEST_ID_HEADER],
        max_age=3600,
    )

    api = APIRouter(prefix=API_PREFIX)
    api.include_router(health.router)
    api.include_router(auth_routes.router)
    api.include_router(projects.router)
    api.include_router(documents.router)
    api.include_router(chunks.router)
    api.include_router(embeddings.router)
    api.include_router(job_routes.router)
    api.include_router(preview.router)
    api.include_router(query.router)
    api.include_router(rerank.router)
    api.include_router(evaluate.router)
    api.include_router(cost.router)
    api.include_router(datasets.router)
    api.include_router(evaluations.router)
    api.include_router(pipelines.router)
    api.include_router(pipelines.execute_router)
    api.include_router(export.router)
    api.include_router(presets.router)
    api.include_router(analyze.router)
    api.include_router(suggest.router)
    api.include_router(recommend.router)
    api.include_router(guide.router)
    api.include_router(bench.router)
    api.include_router(bench.authed)
    app.include_router(api)

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {
            "name": settings.app_name,
            "version": __version__,
            "status": "online",
            "docs": "/api/docs",
        }

    return app


app = create_app()
