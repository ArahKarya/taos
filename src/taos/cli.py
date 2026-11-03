"""Entry point CLI `taos`. Subcommand (`init`, `doctor`) ditambahkan di issue berikutnya."""

from typing import Annotated

import typer

import taos

app = typer.Typer(
    name="taos",
    help="Trading Agent Operating System.",
    add_completion=False,
)


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"taos {taos.__version__}")
        raise typer.Exit


@app.callback(invoke_without_command=True)
def root(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Tampilkan versi lalu keluar.",
            callback=_print_version,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Trading Agent Operating System."""
    del version  # sudah ditangani callback eager `_print_version`
    # Tanpa subcommand, tampilkan bantuan dengan exit 0 (Click >= 8.2 memakai exit 2).
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


def main() -> None:
    app()
