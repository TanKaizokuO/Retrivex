"""Retrivex command line interface."""

import typer

from retrivex import __version__

app = typer.Typer(help="Retrivex command line.", no_args_is_help=True)


@app.callback()
def main() -> None:
    """Retrivex command line."""


@app.command()
def version() -> None:
    """Print the Retrivex version."""
    typer.echo(__version__)


if __name__ == "__main__":
    app()
