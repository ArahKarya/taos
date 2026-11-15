"""`taos data status | backfill | export`: Data Hub (docs/data-hub.md).

`status` hanya membaca berkas lokal. `backfill` mengisi/menyegarkan riwayat dari arsip publik
Binance + REST (tanpa kunci), satu penulis sekaligus. `export` menulis CSV dari hub.
"""

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, profile_paths
from taos.datahub.coverage import SeriesCoverage, scan_coverage
from taos.datahub.errors import BanError, CooldownError, DataHubError, HubBusyError
from taos.datahub.export import export_csv, verify_series
from taos.datahub.names import SOURCE_BINANCE, from_ms, hub_root, iso_z
from taos.datahub.runner import SyncPlan, run_sync
from taos.datahub.store import HubStore
from taos.datahub.sync import Event
from taos.datahub.targets import Target, targets_for_config, targets_for_home

EXIT_BUSY = 3
EXIT_COOLDOWN = 4
MIB = 1024 * 1024
data_app = typer.Typer(
    help="Data Hub: riwayat pasar lokal (parquet) untuk chart, backtest, belajar."
)

Profile = Annotated[str | None, typer.Option("--profile", "-p", help="Hanya simbol profil ini.")]
Symbol = Annotated[str | None, typer.Option("--symbol", help="Mis. BTC/USDT.")]
Timeframe = Annotated[str | None, typer.Option("--timeframe", help="Mis. 1h.")]
AsJson = Annotated[bool, typer.Option("--json", help="Keluaran JSON.")]


def _day(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise typer.BadParameter("use YYYY-MM-DD (UTC)") from None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _targets(profile: str | None) -> tuple[Target, ...]:
    if profile is None:
        return targets_for_home()
    try:
        return targets_for_config(load_config(profile_paths(profile).config))
    except (ConfigError, ProfileError, OSError) as exc:
        raise typer.BadParameter(
            f"profile '{profile}' is not readable ({type(exc).__name__})"
        ) from None


def _size(count: int) -> str:
    tenths = count * 10 // MIB
    return f"{tenths // 10}.{tenths % 10} MiB"


def _when(ms: int | None) -> str:
    return "-" if ms is None else iso_z(from_ms(ms))


def _row(s: SeriesCoverage) -> str:
    if s.candles == 0:
        return f"{s.source:8} {s.symbol:12} {s.timeframe:4} (no data yet)"
    return (
        f"{s.source:8} {s.symbol:12} {s.timeframe:4} {_when(s.first_ms)} {_when(s.last_ms)} "
        f"{s.candles:>9} {s.missing:>7} {s.gaps:>5} {_size(s.bytes):>10} {_when(s.updated_ms)}"
    )


@data_app.command("status")
def status_command(
    verify: Annotated[bool, typer.Option("--verify", help="Validasi penuh tiap bulan.")] = False,
    as_json: AsJson = False,
) -> None:
    """Cakupan hub: rentang, jumlah candle, celah, ukuran, waktu update (hanya baca)."""
    root = hub_root()
    configured = [(t.source, t.symbol, tf) for t in targets_for_home() for tf in t.timeframes]
    try:
        found = scan_coverage(root, configured=configured)
    except DataHubError as exc:
        typer.echo(f"Error: {exc}")
        raise typer.Exit(1) from None
    if as_json:
        typer.echo(json.dumps([asdict(s) for s in found], indent=2))
    else:
        typer.echo(f"Data Hub: {root}")
        typer.echo("source   symbol       tf   from                 to                   "
                   "  candles missing  gaps       size updated")  # fmt: skip
        for s in found:
            typer.echo(_row(s))
        if not found:
            typer.echo("(empty: run `taos data backfill`)")
    bad = _verify(root, found) if verify else 0
    raise typer.Exit(1 if bad else 0)


def _verify(root: Path, found: list[SeriesCoverage]) -> int:
    store = HubStore(root)
    bad = 0
    for s in found:
        if s.candles == 0:
            continue
        report = verify_series(store, s.source, s.symbol, s.timeframe)
        verdict = "OK" if report.error is None else f"INVALID: {report.error}"
        typer.echo(f"verify {s.symbol} {s.timeframe}: {verdict}; {report.candles} candles, "
                   f"{len(report.gaps)} gap(s)")  # fmt: skip
        for first, nxt, missing in report.gaps[:5]:
            typer.echo(f"  gap {_when(first)} .. {_when(nxt)} ({missing} missing)")
        bad += report.error is not None
    return bad


def _event_line(event: Event, *, as_json: bool) -> str:
    if as_json:
        return json.dumps({"kind": event.kind, "symbol": event.symbol, "timeframe": event.timeframe,
                           "month": event.month, "status": event.status, "rows": event.rows,
                           "error": event.error})  # fmt: skip
    where = f" {event.month}" if event.month else ""
    tail = f" error={event.error}" if event.error else ""
    return f"{event.symbol} {event.timeframe}{where}: {event.status} (+{event.rows}){tail}"


@data_app.command("backfill")
def backfill_command(  # noqa: PLR0913, PLR0917 - opsi CLI (typer)
    symbol: Symbol = None,
    timeframe: Timeframe = None,
    since: Annotated[str | None, typer.Option("--since", help="Mulai dari YYYY-MM-DD.")] = None,
    profile: Profile = None,
    budget_minutes: Annotated[int | None, typer.Option("--budget-minutes", min=1)] = None,
    refresh_only: Annotated[bool, typer.Option("--refresh-only")] = False,
    progress_json: Annotated[bool, typer.Option("--progress-json", hidden=True)] = False,
) -> None:
    """Isi/segarkan hub: arsip bulanan/harian (checksum) lalu REST. Aman diulang/dilanjutkan."""
    plan = SyncPlan(
        _targets(profile), symbol, timeframe, _day(since) if since else None,
        None if budget_minutes is None else budget_minutes * 60, refresh_only,
    )  # fmt: skip
    echo = typer.echo
    try:
        results = run_sync(plan, progress=lambda e: echo(_event_line(e, as_json=progress_json)))
    except HubBusyError:
        echo("busy: another process is writing the data hub")
        raise typer.Exit(EXIT_BUSY) from None
    except CooldownError as exc:
        echo(f"cooling down until {_when(exc.until_ms)} (rate limit or ban); nothing was requested")
        raise typer.Exit(EXIT_COOLDOWN) from None
    except BanError as exc:
        echo(f"stopped: the exchange asked us to back off (HTTP {exc.status}); cooldown recorded")
        raise typer.Exit(EXIT_COOLDOWN) from None
    except DataHubError as exc:
        echo(f"Error: {exc}")
        raise typer.Exit(1) from None
    failed = [r for r in results if r.status == "error"]
    stopped = any(r.status == "stopped" for r in results)
    echo(f"done: {len(results)} series, {sum(r.rows_written for r in results)} new candles"
         f"{', time budget reached (run again to continue)' if stopped else ''}")  # fmt: skip
    raise typer.Exit(1 if failed else 0)


@data_app.command("export")
def export_command(  # noqa: PLR0913, PLR0917 - opsi CLI (typer)
    symbol: Annotated[str, typer.Option("--symbol", help="Mis. BTC/USDT.")],
    timeframe: Annotated[str, typer.Option("--timeframe", help="Mis. 1h.")],
    start: Annotated[str, typer.Option("--from", help="Awal YYYY-MM-DD (UTC).")],
    end: Annotated[str, typer.Option("--to", help="Akhir (eksklusif) YYYY-MM-DD.")],
    csv: Annotated[Path, typer.Option("--csv", help="Berkas CSV tujuan.")],
    source: Annotated[str, typer.Option("--source")] = SOURCE_BINANCE,
    force: Annotated[bool, typer.Option("--force", help="Timpa berkas yang ada.")] = False,
) -> None:
    """Ekspor candle hub ke CSV (harga sebagai teks desimal eksak)."""
    try:
        count = export_csv(HubStore(hub_root()), source, symbol, timeframe, start=_day(start),
                           end=_day(end), path=csv, force=force)  # fmt: skip
    except DataHubError as exc:
        typer.echo(f"Error: {exc}")
        raise typer.Exit(1) from None
    typer.echo(f"wrote {count} candles to {csv}")
