"""`taos autopilot status|off|run-now --profile P` (A1). `status` hanya baca; `off` seketika.

`off` menulis `autopilot_state = off` di state.db (daemon membaca ulang sebelum setiap aksi), jadi
bekerja juga saat dashboard mati. Menyalakan lagi tidak ada di sini: operator menulis
`autopilot.enabled` (web U4a atau config.yaml) lalu me-restart daemon.
"""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from typing import Annotated, cast

import typer

from taos.autopilot.store import AutopilotStore, Decision, configured_gap
from taos.autopilot.view import autopilot_view, zulu
from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, ProfilePaths, profile_paths
from taos.journal import db

autopilot_app = typer.Typer(
    help="Autopilot strategi (A1): lihat status, matikan, minta siklus sekarang."
)
Profile = Annotated[str, typer.Option("--profile", "-p", help="Nama profil.")]


def _paths(profile: str) -> ProfilePaths:
    try:
        paths = profile_paths(profile)
    except ProfileError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    if not paths.config.exists():
        typer.echo(f"Error: profile '{profile}' not found", err=True)
        raise typer.Exit(1)
    return paths


def _view(paths: ProfilePaths) -> dict[str, object]:
    try:
        config = load_config(paths.config)
    except ConfigError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    now = datetime.now(UTC)
    if not paths.state_db.is_file():
        conn = sqlite3.connect(":memory:")
        db.migrate(conn, "state")  # belum pernah jalan: tampilkan bentuk kosong yang sama
    else:
        conn = sqlite3.connect(f"{paths.state_db.resolve().as_uri()}?mode=ro", uri=True)
    with closing(conn):
        return autopilot_view(conn, paths.name, config.autopilot, now)


@autopilot_app.command("status")
def status_command(
    profile: Profile,
    as_json: Annotated[bool, typer.Option("--json", help="Keluaran JSON.")] = False,
) -> None:
    """Status autopilot, kuota hari ini, dan keputusan terbaru (hanya baca)."""
    data = _view(_paths(profile))
    if as_json:
        typer.echo(json.dumps(data, ensure_ascii=False, indent=2))
        return
    quota = cast("dict[str, int]", data["quota"])
    typer.echo(f"autopilot {data['state']} since {data['since'] or '-'}: {data['reason'] or '-'}")
    typer.echo(f"next cycle: {data['next_cycle_at'] or '-'}")
    typer.echo(f"today: {quota['actions_used']}/{quota['actions_max']} actions,"
               f" {quota['backtests_used']}/{quota['backtests_max']} backtests")  # fmt: skip
    for item in cast("list[dict[str, object]]", data["decisions"])[:20]:
        typer.echo(f"  {item['at']} {item['action']} {item['strategy'] or '-'}"
                   f" {item['verdict']}: {item['detail'] or ''}")  # fmt: skip


@autopilot_app.command("off")
def off_command(profile: Profile) -> None:
    """Matikan autopilot SEKETIKA (tanpa konfirmasi: mematikan selalu aman)."""
    paths = _paths(profile)
    store = AutopilotStore(paths.state_db, paths.name)
    before = store.state()
    previous = before.state if before is not None else "off"
    reason = "turned off from the CLI"
    store.set_state("off", reason)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    store.record(Decision(f"cli-{stamp}", "off", "applied", detail=f"{previous} -> off: {reason}"))
    typer.echo(f"autopilot off (was {previous}). Turn it on again by writing autopilot.enabled"
               " (web settings or config.yaml) and restarting taos run.")  # fmt: skip


@autopilot_app.command("run-now")
def run_now_command(profile: Profile) -> None:
    """Minta satu siklus SEKARANG: hanya jadwal job `autopilot` yang dimajukan (A1 §5.3).

    Daemon `taos run` menjalankan siklus pada tick berikutnya dengan semua pagarnya. Ditolak bila
    autopilot bukan `on`, siklus sedang berjalan, atau siklus jalan/diminta < 10 menit lalu.
    """
    paths = _paths(profile)
    if not paths.state_db.is_file():  # belum pernah jalan: jangan membuat state.db dari sini
        typer.echo(
            "Refused (autopilot_not_on): autopilot has not run on this profile yet", err=True
        )
        raise typer.Exit(1)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    store = AutopilotStore(paths.state_db, paths.name)
    found = store.run_now(f"cli-{stamp}", "the CLI", gap=configured_gap(paths.config))
    if not found.ok:
        typer.echo(f"Refused ({found.code}): {found.detail}", err=True)
        raise typer.Exit(1)
    at = zulu(found.at) if found.at is not None else "-"
    typer.echo(f"autopilot cycle requested for {at}; taos run starts it within seconds"
               " (all cycle guardrails still apply). Watch: taos autopilot status.")  # fmt: skip
