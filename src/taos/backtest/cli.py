"""Subcommand `taos backtest`: `run` (bawaan, satu periode), `sweep`, `walkforward` (F8, B48), dan
`trials` (registri percobaan, Q1/B64).

`taos backtest <skill> ...` tetap berarti satu run: argumen pertama yang bukan nama subcommand
diteruskan ke `run`, jadi perilaku dan skrip lama tidak berubah. Strategi yang kebetulan bernama
`sweep`, `walkforward`, atau `trials` dijalankan dengan `taos backtest run <skill>`.
"""

from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated

import typer
from typer import core

from taos.backtest.command import BacktestRequest, backtest_profile, parse_day
from taos.backtest.edge import EdgeOptions
from taos.backtest.harness import DEFAULT_MAX_DRAWDOWN, MIN_TRADES, WalkForwardPlan
from taos.backtest.harness_command import (
    HarnessRequest,
    parse_span,
    sweep_profile,
    walkforward_profile,
)
from taos.backtest.proxy import parse_price_proxy
from taos.backtest.trials_command import trials_profile
from taos.eval.significance import DEFAULT_RUNS

MAX_BPS = Decimal(1000)  # 10%: di atas itu hampir pasti salah ketik
_DEFAULT = "run"
_HELP = frozenset({"--help", "-h"})


class _DefaultRunGroup(core.TyperGroup):
    # Typer membungkus Context Click dengan tipe sendiri; objek yang diterima sama.
    def parse_args(self, ctx: typer.Context, args: list[str]) -> list[str]:  # pyright: ignore[reportIncompatibleMethodOverride]
        if args and args[0] not in self.commands and args[0] not in _HELP:
            args = [_DEFAULT, *args]
        return super().parse_args(ctx, args)


backtest_app = typer.Typer(
    cls=_DefaultRunGroup,
    help="Uji strategi atas data historis (hanya bagian script; Risk Engine yang sama).",
)

Skill = Annotated[str, typer.Argument(help="Nama strategi (folder di skills/ profil).")]
Profile = Annotated[str, typer.Option("--profile", "-p", help="Nama profil.")]
Start = Annotated[str, typer.Option("--from", help="Awal periode, YYYY-MM-DD (UTC).")]
End = Annotated[str, typer.Option("--to", help="Akhir periode (eksklusif), YYYY-MM-DD.")]
Timeframe = Annotated[str | None, typer.Option("--timeframe", help="Ganti timeframe strategi.")]
FeeBps = Annotated[str, typer.Option("--fee-bps", help="Fee per fill, bps.")]
VenueFeeBps = Annotated[
    str | None,
    typer.Option("--fee-bps", help="Fee per fill, bps (bawaan: fee venue paper profil)."),
]
CsvPath = Annotated[Path | None, typer.Option("--csv", help="Tulis tabel ke file CSV.")]
SlipBps = Annotated[str, typer.Option("--slippage-bps", help="Slippage konstan per fill, bps.")]
AsJson = Annotated[bool, typer.Option("--json", help="Keluaran JSON (uang sebagai string).")]
Grid = Annotated[
    list[str] | None,
    typer.Option("--grid", help="Jalur=v1,v2 ke spesifikasi strategi, mis. stop.mult=1.5,2,3."),
]
ObjectiveOpt = Annotated[
    str, typer.Option("--objective", help="Kriteria seleksi: return, sharpe, expectancy.")
]
MaxDd = Annotated[
    str, typer.Option("--max-dd", help="Set dengan max drawdown di atas ini (%) tidak dipilih.")
]
MinTrades = Annotated[
    int,
    typer.Option(
        "--min-trades", help="Set dengan trade train lebih sedikit tidak dipilih (0=mati)."
    ),
]
Jobs = Annotated[int, typer.Option("--jobs", help="Proses paralel (hasil tetap sama).")]
McRuns = Annotated[
    int, typer.Option("--mc-runs", help="Simulasi entry acak untuk uji edge (100..10000).")
]
Seed = Annotated[
    int | None, typer.Option("--seed", help="Seed simulasi (bawaan: dari strategi + periode).")
]
NoRecord = Annotated[
    bool, typer.Option("--no-record", help="Jangan catat percobaan ini di registri profil.")
]
PriceProxy = Annotated[
    str | None,
    typer.Option(
        "--price-proxy",
        help="Perps: harga + ATR dari Binance spot BASE/USDT di Data Hub lokal (binance-spot);"
        " funding dan basis tidak disimulasikan.",
    ),
]
# U4b (B62): hanya untuk job web "backtest versi ini" (folder skills sementara milik daemon).
SkillsDir = Annotated[
    Path | None, typer.Option("--skills-dir", hidden=True, help="Muat strategi dari folder ini.")
]


def non_negative(value: str, option: str) -> Decimal:
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise ValueError(f"{option} must be a number") from None
    if not number.is_finite() or number < 0 or number >= MAX_BPS:
        raise ValueError(f"{option} must be between 0 and {MAX_BPS}")
    return number


def _request(  # noqa: PLR0913, PLR0917 - opsi bersama semua subcommand
    strategy: str,
    profile: str,
    start: str,
    end: str,
    timeframe: str | None,
    fees: tuple[str, str],
    skills_dir: Path | None = None,
    price_proxy: str | None = None,
) -> BacktestRequest:
    return BacktestRequest(
        profile=profile,
        strategy=strategy,
        start=parse_day(start),
        end=parse_day(end),
        timeframe=timeframe,
        fee_bps=non_negative(fees[0], "--fee-bps"),
        slippage_bps=non_negative(fees[1], "--slippage-bps"),
        skills_dir=skills_dir,
        price_proxy=parse_price_proxy(price_proxy),
    )


def _fail(exc: Exception) -> typer.Exit:
    typer.echo(f"Error: {exc}")
    return typer.Exit(1)


@backtest_app.command("run")
def run_command(  # noqa: PLR0913, PLR0917 - opsi CLI (typer)
    strategy: Skill,
    profile: Profile,
    start: Start,
    end: End,
    timeframe: Timeframe = None,
    fee_bps: FeeBps = "10",
    slippage_bps: SlipBps = "5",
    as_json: AsJson = False,
    skills_dir: SkillsDir = None,
    mc_runs: McRuns = DEFAULT_RUNS,
    seed: Seed = None,
    no_record: NoRecord = False,
    price_proxy: PriceProxy = None,
) -> None:
    """Satu backtest atas satu periode (bawaan: `taos backtest <skill>`)."""
    try:
        request = _request(strategy, profile, start, end, timeframe, (fee_bps, slippage_bps),
                           skills_dir, price_proxy)  # fmt: skip
        edge = EdgeOptions(runs=mc_runs, seed=seed, record=not no_record)
    except ValueError as exc:
        raise _fail(exc) from None
    raise typer.Exit(backtest_profile(request, write=typer.echo, as_json=as_json, edge=edge))


def _harness(  # noqa: PLR0913, PLR0917 - opsi bersama sweep dan walk-forward
    base: BacktestRequest,
    grid: list[str] | None,
    objective: str,
    limits: tuple[str, int],
    jobs: int,
    fee_bps: str | None,
) -> HarnessRequest:
    max_dd, min_trades = limits
    fee = None if fee_bps is None else non_negative(fee_bps, "--fee-bps")
    try:
        drawdown = Decimal(max_dd)
    except InvalidOperation:
        raise ValueError("--max-dd must be a number") from None
    return HarnessRequest(
        base=base, grid=tuple(grid or ()), objective=objective, max_drawdown_pct=drawdown,
        min_trades=min_trades, jobs=jobs, fee_bps=fee,
    )  # fmt: skip


@backtest_app.command("sweep")
def sweep_command(  # noqa: PLR0913, PLR0917 - opsi CLI (typer)
    strategy: Skill,
    profile: Profile,
    start: Start,
    end: End,
    grid: Grid = None,
    objective: ObjectiveOpt = "return",
    max_dd: MaxDd = str(DEFAULT_MAX_DRAWDOWN),
    min_trades: MinTrades = MIN_TRADES,
    jobs: Jobs = 1,
    csv_path: CsvPath = None,
    fee_bps: VenueFeeBps = None,
    slippage_bps: SlipBps = "5",
    as_json: AsJson = False,
    no_record: NoRecord = False,
    price_proxy: PriceProxy = None,
) -> None:
    """Semua kombinasi grid atas SATU periode. In-sample: bukan perkiraan kinerja."""
    try:
        base = _request(strategy, profile, start, end, None, (fee_bps or "10", slippage_bps),
                        price_proxy=price_proxy)  # fmt: skip
        request = _harness(base, grid, objective, (max_dd, min_trades), jobs, fee_bps)
    except ValueError as exc:
        raise _fail(exc) from None
    code = sweep_profile(request, write=typer.echo, as_json=as_json, csv_path=csv_path,
                         edge=EdgeOptions(record=not no_record))  # fmt: skip
    raise typer.Exit(code)


@backtest_app.command("walkforward")
def walkforward_command(  # noqa: PLR0913, PLR0917 - opsi CLI (typer)
    strategy: Skill,
    profile: Profile,
    start: Start,
    end: End,
    train: Annotated[str, typer.Option("--train", help="Panjang periode train, mis. 90d.")],
    test: Annotated[str, typer.Option("--test", help="Panjang periode test, mis. 30d.")],
    step: Annotated[
        str | None, typer.Option("--step", help="Geser jendela (bawaan = --test).")
    ] = None,
    holdout: Annotated[
        str | None,
        typer.Option("--holdout", help="Sisihkan periode terakhir, dinilai sekali, mis. 30d."),
    ] = None,
    grid: Grid = None,
    objective: ObjectiveOpt = "return",
    max_dd: MaxDd = str(DEFAULT_MAX_DRAWDOWN),
    min_trades: MinTrades = MIN_TRADES,
    jobs: Jobs = 1,
    csv_path: CsvPath = None,
    fee_bps: VenueFeeBps = None,
    slippage_bps: SlipBps = "5",
    as_json: AsJson = False,
    skills_dir: SkillsDir = None,
    mc_runs: McRuns = DEFAULT_RUNS,
    seed: Seed = None,
    no_record: NoRecord = False,
    price_proxy: PriceProxy = None,
) -> None:
    """Pilih set di train, uji di test berikutnya; hanya out-of-sample yang dilaporkan."""
    try:
        base = _request(strategy, profile, start, end, None, (fee_bps or "10", slippage_bps),
                        skills_dir, price_proxy)  # fmt: skip
        request = _harness(base, grid, objective, (max_dd, min_trades), jobs, fee_bps)
        plan = WalkForwardPlan(
            train=parse_span(train),
            test=parse_span(test),
            step=parse_span(step) if step else None,
            holdout=parse_span(holdout) if holdout else None,
        )
        edge = EdgeOptions(runs=mc_runs, seed=seed, record=not no_record)
    except ValueError as exc:
        raise _fail(exc) from None
    code = walkforward_profile(request, plan, write=typer.echo, as_json=as_json,
                               csv_path=csv_path, edge=edge)  # fmt: skip
    raise typer.Exit(code)


@backtest_app.command("trials")
def trials_command(
    profile: Profile,
    strategy: Annotated[str | None, typer.Option("--strategy", help="Hanya strategi ini.")] = None,
    as_json: AsJson = False,
) -> None:
    """Percobaan strategi yang tercatat (Q1): baris dan total per strategi (hanya baca)."""
    raise typer.Exit(trials_profile(profile, strategy, write=typer.echo, as_json=as_json))
