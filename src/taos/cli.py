"""Entry point CLI `taos`."""

import json
from pathlib import Path
from typing import Annotated

import typer

import taos
from taos.chat import ChatOptions, run_chat
from taos.config.profile import ProfileError, init_profile
from taos.doctor import render_table, report_to_dict, run_doctor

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


@app.command("init")
def init_command(
    profile: Annotated[str, typer.Argument(help="Nama profil, mis. binance-paper.")],
    force: Annotated[
        bool, typer.Option("--force", help="Backup profil yang ada lalu buat ulang.")
    ] = False,
) -> None:
    """Buat profil baru: config.yaml, .env (600), DB termigrasi, folder log."""
    try:
        result = init_profile(profile, force=force)
    except ProfileError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    paths = result.paths
    if result.backup is not None:
        typer.echo(f"Backup profil lama: {result.backup}")
    typer.echo(f"Profil '{paths.name}' dibuat di {paths.root}")
    typer.echo(f"  1. Isi rahasia di {paths.env} (izin tetap 600)")
    typer.echo(f"  2. Sesuaikan {paths.config}")
    typer.echo(f"  3. Jalankan: taos doctor --profile {paths.name}")


@app.command("doctor")
def doctor_command(
    profile: Annotated[str, typer.Option("--profile", "-p", help="Nama profil yang diperiksa.")],
    as_json: Annotated[bool, typer.Option("--json", help="Output JSON untuk mesin.")] = False,
) -> None:
    """Periksa profil secara offline. Exit 0 jika semua lulus, 1 jika ada yang gagal."""
    report = run_doctor(profile)
    if as_json:
        typer.echo(json.dumps(report_to_dict(report), ensure_ascii=False, indent=2))
    else:
        typer.echo(render_table(report))
    raise typer.Exit(0 if report.ok else 1)


@app.command("chat")
def chat_command(
    profile: Annotated[str, typer.Option("--profile", "-p", help="Nama profil.")],
    resume: Annotated[
        str | None, typer.Option("--resume", help="Lanjutkan sesi dengan ID ini.")
    ] = None,
    toolsets: Annotated[
        str | None,
        typer.Option("--toolsets", help="Toolset aktif, dipisah koma (default: agent.toolsets)."),
    ] = None,
    provider_script: Annotated[
        Path | None,
        typer.Option("--provider-script", hidden=True, help="Respons model berskrip (test)."),
    ] = None,
) -> None:
    """Sesi chat interaktif dengan agent (in-process)."""
    selected = tuple(t.strip() for t in toolsets.split(",") if t.strip()) if toolsets else None
    options = ChatOptions(
        profile=profile, resume=resume, toolsets=selected, provider_script=provider_script
    )
    raise typer.Exit(run_chat(options, write=typer.echo))


def main() -> None:
    app()
