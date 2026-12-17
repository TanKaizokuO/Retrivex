"""FastAPI application factory."""

from fastapi import FastAPI

from retrivex import __version__


def create_app() -> FastAPI:
    """Build the API application."""
    app = FastAPI(title="Retrivex", version=__version__)

    @app.get("/api/v1/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
