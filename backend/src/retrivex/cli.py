"""Retrivex command line interface."""

import asyncio
import contextlib
import json
import logging
import signal
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import SQLAlchemyError

from retrivex import __version__
from retrivex.bench.cli import app as bench_app
from retrivex.config import Settings, get_settings
from retrivex.db.session import create_engine, create_sessionmaker, create_unpooled_engine
from retrivex.errors import AppError
from retrivex.logging import configure_logging
from retrivex.presets import service as preset_service
from retrivex.safe_errors import describe_database_error
from retrivex.usage import UsageLedger

if TYPE_CHECKING:
    from fastapi import FastAPI

log = logging.getLogger(__name__)

app = typer.Typer(help="Retrivex command line.", no_args_is_help=True)
app.add_typer(bench_app, name="bench")


@app.callback()
def main() -> None:
    """Retrivex command line."""


@app.command()
def version() -> None:
    """Print the Retrivex version."""
    typer.echo(__version__)


def _documentation_app() -> "FastAPI":
    """The application as the generated documents describe it, the same whatever the environment.
    Log lines of building it go to stderr; no database is touched."""
    with contextlib.redirect_stdout(sys.stderr):
        from retrivex.main import create_app

        settings = Settings(_env_file=None, app_name="Retrivex", environment="development")
        return create_app(settings)


def _openapi_json() -> str:
    """The API's OpenAPI document, the same bytes whatever the environment."""
    app = _documentation_app()
    with contextlib.redirect_stdout(sys.stderr):
        schema = app.openapi()
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


@app.command("routes")
def routes_command(
    markdown: Annotated[
        bool, typer.Option("--markdown", help="Print the API reference (docs/api.md).")
    ] = False,
) -> None:
    """List the API routes with their authentication."""
    web = _documentation_app()
    from retrivex import docs_sync

    routes = docs_sync.collect_routes(web)
    if markdown:
        typer.echo(docs_sync.render_api(routes), nl=False)
        return
    for route in routes:
        typer.echo(f"{route.method:6} {route.path}  {route.auth}")


@app.command("docs")
def docs_command(
    check: Annotated[
        bool, typer.Option("--check", help="Write nothing; exit 1 if a file is out of date.")
    ] = False,
    root: Annotated[
        Path | None, typer.Option("--root", help="Repository root (default: this checkout).")
    ] = None,
) -> None:
    """Regenerate docs/api.md and the generated blocks of README.md and docs/write-up.md."""
    web = _documentation_app()
    from retrivex import docs_sync

    try:
        changed = docs_sync.sync(root or docs_sync.ROOT, docs_sync.collect_routes(web), check=check)
    except docs_sync.DocsError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    if not changed:
        typer.echo("docs: up to date")
        return
    for name in changed:
        typer.echo(f"{'out of date' if check else 'written'}: {name}")
    if check:
        typer.echo("run `uv run retrivex docs` and commit the result", err=True)
        raise typer.Exit(code=1)


@app.command("openapi")
def openapi_command(
    out: Annotated[
        Path | None, typer.Option("--out", help="Write here instead of standard output.")
    ] = None,
) -> None:
    """Print the OpenAPI document (`make contract-gen` writes it and the TypeScript types)."""
    document = _openapi_json()
    if out is None:
        typer.echo(document, nl=False)
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(document, encoding="utf-8", newline="\n")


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


async def _seed_presets() -> preset_service.SeedReport:
    engine = create_engine(get_settings())
    try:
        async with create_sessionmaker(engine)() as session:
            return await preset_service.seed(session)
    finally:
        await engine.dispose()


@app.command("seed-presets")
def seed_presets_command() -> None:
    """Insert or update the builtin presets (safe to repeat; an edited preset is left alone)."""
    configure_logging(get_settings().debug)
    try:
        report = asyncio.run(_seed_presets())
    except (SQLAlchemyError, OSError) as exc:
        typer.echo(f"error: {describe_database_error(exc)}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(
        f"presets: {report.inserted} inserted, {report.updated} updated, "
        f"{report.unchanged} unchanged"
    )
    if report.failed_files:
        typer.echo(f"error: could not load {', '.join(report.failed_files)}", err=True)
        raise typer.Exit(code=1)


def _alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "db" / "migrations"))
    return config


# How long `migrate` waits for a database that cannot be reached yet (after a reboot, say).
MIGRATE_WAIT_SECONDS = 60.0
MIGRATE_RETRY_SECONDS = 1.0


def _unreachable(exc: BaseException) -> bool:
    """A failed connection that may work later; not a wrong password or database name."""
    code = getattr(getattr(exc, "orig", None), "sqlstate", None) or ""
    # OSError: refused, unknown host, timed out. 57P03: the server is starting up.
    return isinstance(exc, OSError) or code == "57P03" or code.startswith("08")


async def _wait_for_database(settings: Settings) -> None:
    """Connect once, trying again while the database cannot be reached."""
    engine = create_unpooled_engine(settings)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + MIGRATE_WAIT_SECONDS
    waiting = False
    try:
        while True:
            try:
                async with engine.connect():
                    return
            except (SQLAlchemyError, OSError) as exc:
                if not _unreachable(exc) or loop.time() >= deadline:
                    raise
            if not waiting:
                typer.echo("waiting for the database", err=True)
                waiting = True
            await asyncio.sleep(MIGRATE_RETRY_SECONDS)
    finally:
        await engine.dispose()


@app.command("migrate")
def migrate_command() -> None:
    """Bring the database schema up to date (safe to repeat)."""
    configure_logging(get_settings().debug)
    try:
        asyncio.run(_wait_for_database(get_settings()))
        command.upgrade(_alembic_config(), "head")
    except (SQLAlchemyError, OSError) as exc:
        typer.echo(f"error: {describe_database_error(exc)}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo("database is up to date")


@app.command("seed-demo")
def seed_demo_command(
    reset: Annotated[
        bool, typer.Option("--reset", help="Delete the seeded demo project and make it again.")
    ] = False,
) -> None:
    """Load the demo account and its sample data (only with RETRIVEX_SEED_DEMO=true)."""
    from retrivex.services import demo_seed

    settings = get_settings()
    configure_logging(settings.debug)
    try:
        report = asyncio.run(demo_seed.seed_demo(settings, reset=reset))
    except demo_seed.SeedRefused as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from None
    except (demo_seed.SeedFailed, AppError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    except (SQLAlchemyError, OSError) as exc:  # TimeoutError is an OSError
        typer.echo(f"error: {describe_database_error(exc)}", err=True)
        raise typer.Exit(code=1) from None
    if report.status == "off":
        typer.echo("demo seed is off")
    elif report.status == "present":
        typer.echo("demo data is already there")
    else:
        typer.echo(
            f"demo data seeded: {report.documents} documents, {report.chunks} chunks, "
            f"{report.questions} questions"
        )


async def _run_worker(concurrency: int | None, once: bool) -> int:
    from retrivex.analysis import service as analysis_service  # noqa: F401  project.analyze
    from retrivex.ingest import processing  # noqa: F401  registers document.process
    from retrivex.jobs.worker import Worker
    from retrivex.services import (  # noqa: F401  register the other job kinds
        ai_analyze,
        chunking_service,
        dataset_service,
        evaluation_runs,
        pipeline_service,
        validate,
    )

    settings = get_settings()
    configure_logging(settings.debug)  # installs the database-value scrubber
    engine = create_engine(settings)
    # As in the API: charges must not wait for a connection a job is holding.
    usage_engine = create_unpooled_engine(settings)
    ledger = UsageLedger(create_sessionmaker(usage_engine), settings.daily_model_call_cap)
    worker = Worker(create_sessionmaker(engine), settings, ledger=ledger)
    # What `docker stop` sends: the running jobs go back to the queue before the process ends.
    # A loop outside the main thread (a test's) cannot take signals.
    with contextlib.suppress(RuntimeError, NotImplementedError):
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, worker.request_stop)
    try:
        await worker.requeue_stale()
        if once:
            return await worker.run_until_idle()
        await worker.run_forever(concurrency)
        return 0
    except Exception as exc:
        # Printed by Python it would show the driver's message; logged, it is scrubbed.
        log.error("worker failed", exc_info=exc, extra={"error_type": type(exc).__name__})
        raise typer.Exit(code=1) from None
    finally:
        await usage_engine.dispose()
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
