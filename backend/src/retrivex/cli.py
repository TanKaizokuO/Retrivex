"""Retrivex command line interface."""

import asyncio
from typing import Annotated

import typer

from retrivex import __version__
from retrivex.config import get_settings
from retrivex.db.session import create_engine, create_sessionmaker
from retrivex.errors import AppError

app = typer.Typer(help="Retrivex command line.", no_args_is_help=True)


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


if __name__ == "__main__":
    app()
