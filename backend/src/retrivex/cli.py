"""Retrivex command line interface."""

import asyncio
from typing import Annotated

import typer

from retrivex import __version__
from retrivex.bench.cli import app as bench_app
from retrivex.config import get_settings
from retrivex.db.session import create_engine, create_sessionmaker
from retrivex.errors import AppError

app = typer.Typer(help="Retrivex command line.", no_args_is_help=True)
app.add_typer(bench_app, name="bench")


@app.callback()
def main() -> None:
    """Retrivex command line."""


@app.command()
def version() -> None:
    """Print the Retrivex version."""
    typer.echo(__version__)


async def _create_user(email: str, password: str, admin: bool) -> str:
    from retrivex.services.users import create_user

    engine = create_engine(get_settings())
    try:
        async with create_sessionmaker(engine)() as session:
            user = await create_user(session, email, password, role="admin" if admin else "user")
            return f"{user.role} {user.email} ({user.id})"
    finally:
        await engine.dispose()


@app.command("create-user")
def create_user_command(
    email: Annotated[str, typer.Option("--email", help="Account email.")],
    password: Annotated[
        str,
        typer.Option("--password", prompt=True, hide_input=True, help="Account password."),
    ],
    admin: Annotated[bool, typer.Option("--admin", help="Give the admin role.")] = False,
) -> None:
    """Create a user (use --admin for an administrator, e.g. for preset seeding)."""
    try:
        created = asyncio.run(_create_user(email, password, admin))
    except AppError as exc:
        typer.echo(f"error: {exc.message}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"created {created}")


async def _run_worker(concurrency: int | None, once: bool) -> int:
    from retrivex.analysis import service as analysis_service  # noqa: F401  project.analyze
    from retrivex.ingest import processing  # noqa: F401  registers document.process
    from retrivex.jobs.worker import Worker
    from retrivex.services import (  # noqa: F401  register the other job kinds
        ai_analyze,
        chunking_service,
        dataset_service,
        evaluation_runs,
        validate,
    )

    settings = get_settings()
    engine = create_engine(settings)
    worker = Worker(create_sessionmaker(engine), settings)
    try:
        await worker.requeue_stale()
        if once:
            return await worker.run_until_idle()
        await worker.run_forever(concurrency)
        return 0
    finally:
        await engine.dispose()


@app.command("worker")
def worker_command(
    concurrency: Annotated[
        int | None, typer.Option("--concurrency", min=1, help="Parallel jobs (default: settings).")
    ] = None,
    once: Annotated[bool, typer.Option("--once", help="Run queued jobs, then exit.")] = False,
) -> None:
    """Run the standalone job worker (use with RETRIVEX_RUN_WORKER=false on the API)."""
    try:
        ran = asyncio.run(_run_worker(concurrency, once))
    except KeyboardInterrupt:
        typer.echo("worker stopped")
        return
    if once:
        typer.echo(f"ran {ran} job(s)")


if __name__ == "__main__":
    app()
