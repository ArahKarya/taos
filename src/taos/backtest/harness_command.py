"""`taos backtest sweep|walkforward` (F8, B48): profil, grid, satu kali muat data, lalu harness.

Profil, strategi, cache, dan sumber data sama dengan `taos backtest`. Candle untuk seluruh periode
dimuat sekali (dengan warmup terpanjang dari semua kombinasi) lalu dibagi ke setiap run.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

from taos.backtest import command
from taos.backtest.command import BacktestRequest, BacktestSource
from taos.backtest.edge import EdgeOptions, edge_line
from taos.backtest.edge_command import assess_walkforward, plan_for, record_plan
from taos.backtest.engine import BacktestError
from taos.backtest.fees import default_fee
from taos.backtest.grid import GridError, Variant, expand, parse_grid
from taos.backtest.harness import (
    DEFAULT_MAX_DRAWDOWN,
    MAX_JOBS,
    MIN_TRADES,
    HarnessError,
    Objective,
    WalkForwardPlan,
    parse_objective,
    run_sweep,
    run_walkforward,
)
from taos.backtest.harness_csv import write_walkforward_csv
from taos.backtest.harness_report import render_sweep, render_walkforward, write_csv
from taos.backtest.harness_results import EXPLICIT_FEE
from taos.backtest.overfit import overfit_for_walkforward, overfit_line
from taos.backtest.proxy import SpotProxy, with_banner, with_proxy
from taos.backtest.results import BacktestData, BacktestOptions
from taos.backtest.trial_log import TrialLogError
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.marketdata.source import MarketDataError, timeframe_delta
from taos.obs.logging import configure_logging, shutdown_logging
from taos.runtime import RuntimeConfigError

_SPAN = re.compile(r"^([1-9][0-9]{0,4})([hdw])$")
_UNITS = {"h": timedelta(hours=1), "d": timedelta(days=1), "w": timedelta(weeks=1)}
_ERRORS = (BacktestError, GridError, HarnessError, RuntimeConfigError, TrialLogError)


@dataclass(frozen=True)
class HarnessRequest:
    base: BacktestRequest
    grid: tuple[str, ...] = ()
    objective: str = "return"
    max_drawdown_pct: Decimal = DEFAULT_MAX_DRAWDOWN
    min_trades: int = MIN_TRADES
    jobs: int = 1
    # --fee-bps yang diberikan operator; None = fee venue paper profil (`fees.default_fee`).
    # Harness tidak memakai `base.fee_bps`.
    fee_bps: Decimal | None = None


@dataclass(frozen=True)
class _Setup:
    paths: ProfilePaths
    config: TaosConfig
    variants: tuple[Variant, ...]
    skipped: tuple[str, ...]
    objective: Objective
    fee_bps: Decimal
    fee_source: str
    grid: dict[str, tuple[str, ...]]  # jalur → nilai, untuk `grid_key` percobaan (Q1)


def parse_span(value: str) -> timedelta:
    """`12h`, `90d`, `2w` → timedelta."""
    match = _SPAN.match(value.strip())
    if match is None:
        raise ValueError(f"span '{value}' must look like 12h, 90d or 2w")
    return int(match.group(1)) * _UNITS[match.group(2)]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def sweep_profile(  # noqa: PLR0913 - permintaan + keluaran yang bisa diganti test
    request: HarnessRequest,
    *,
    source: BacktestSource | None = None,
    write: Callable[[str], None] = print,
    as_json: bool = False,
    csv_path: Path | None = None,
    now: Callable[[], datetime] = _utcnow,
    edge: EdgeOptions | None = None,
) -> int:
    try:
        setup = _setup(request, require_grid=True)
        configure_logging(setup.paths.logs)
        try:
            data, options, note, proxy = _load(setup, request.base, source, now())
            result = run_sweep(
                setup.variants, setup.config, data, options, setup.objective,
                jobs=request.jobs, skipped=setup.skipped,
            )  # fmt: skip
        finally:
            shutdown_logging()
        result = replace(result, fee_source=setup.fee_source)
        if csv_path is not None:
            write_csv(csv_path, result)
        # In-sample: dicatat sebagai percobaan, tetapi tanpa nilai edge (Q1 §2).
        period = (options.start, options.end)
        trial = plan_for(setup.variants[0].strategy, kind="sweep", grid=setup.grid,
                         configs=len(setup.variants), period=period)  # fmt: skip
        record_plan(setup.paths, trial, edge or EdgeOptions(), now)
    except (*_ERRORS, OSError) as exc:
        write(f"Error: {exc}")
        return 1
    if as_json:
        payload = {**result.to_dict(), "trial": trial.to_dict()}
        write(json.dumps(with_proxy(payload, proxy), ensure_ascii=False, indent=2))
    else:
        for line in with_banner(render_sweep(result, setup.config.base_currency), proxy):
            write(line)
        if note:
            write(f"Note: {note}")
    return 0


def walkforward_profile(  # noqa: PLR0913 - permintaan + keluaran yang bisa diganti test
    request: HarnessRequest,
    plan: WalkForwardPlan,
    *,
    source: BacktestSource | None = None,
    write: Callable[[str], None] = print,
    as_json: bool = False,
    csv_path: Path | None = None,
    now: Callable[[], datetime] = _utcnow,
    edge: EdgeOptions | None = None,
) -> int:
    edge = edge or EdgeOptions()
    try:
        setup = _setup(request, require_grid=False)
        _check_plan(plan, setup.variants[0].strategy.spec.timeframe)
        configure_logging(setup.paths.logs)
        try:
            data, options, note, proxy = _load(setup, request.base, source, now())
            result = run_walkforward(
                setup.variants, setup.config, data, options, plan, setup.objective,
                jobs=request.jobs, skipped=setup.skipped,
            )  # fmt: skip
        finally:
            shutdown_logging()
        result = replace(result, fee_source=setup.fee_source)
        if csv_path is not None:
            write_walkforward_csv(csv_path, result)
        sig, trial = assess_walkforward(setup.paths, setup.variants[0].strategy, result, data,
                                        grid=setup.grid, edge=edge)  # fmt: skip
        overfit = overfit_for_walkforward(result, sig)
        record_plan(setup.paths, trial, edge, now)
    except (*_ERRORS, OSError) as exc:
        write(f"Error: {exc}")
        return 1
    if as_json:
        payload = {
            **result.to_dict(),
            "significance": sig.to_dict(),
            "trial": trial.to_dict(),
            "overfit": overfit.to_dict(),
        }
        write(json.dumps(with_proxy(payload, proxy), ensure_ascii=False, indent=2))
    else:
        report = render_walkforward(result, setup.config.base_currency)
        for line in with_banner([*report, edge_line(sig), overfit_line(overfit)], proxy):
            write(line)
        if note:
            write(f"Note: {note}")
    return 0


def _setup(request: HarnessRequest, *, require_grid: bool) -> _Setup:
    if require_grid and not request.grid:
        raise GridError("sweep needs at least one --grid path=v1,v2,...")
    if not 1 <= request.jobs <= MAX_JOBS:
        raise HarnessError(f"--jobs must be between 1 and {MAX_JOBS}")
    objective = parse_objective(request.objective, request.max_drawdown_pct, request.min_trades)
    paths, config, strategy = command.prepare(request.base)
    _check_aligned(request.base.start, strategy.spec.timeframe)
    axes = parse_grid(request.grid, strategy.spec)
    variants, skipped = expand(strategy, axes)
    if request.fee_bps is not None:
        fee_bps, fee_source = request.fee_bps, EXPLICIT_FEE
    else:
        fee_bps, fee_source = default_fee(config)
    grid = {a.path: a.values for a in axes}
    return _Setup(paths, config, variants, skipped, objective, fee_bps, fee_source, grid)


def _check_aligned(start: datetime, timeframe: str) -> None:
    """Awal yang tidak sejajar candle membuat batas jendela jatuh di tengah candle."""
    span = timeframe_delta(timeframe)
    epoch = datetime.fromtimestamp(0, tz=UTC)
    aligned = epoch + (start - epoch) // span * span
    if aligned != start:
        raise HarnessError(
            f"--from {start.isoformat()} is not aligned to the strategy timeframe ({timeframe});"
            f" use {aligned.isoformat()}"
        )


def _check_plan(plan: WalkForwardPlan, timeframe: str) -> None:
    # Batas jendela di tengah candle membuat candle itu hilang dari train maupun test.
    span = timeframe_delta(timeframe)
    spans = (("--train", plan.train), ("--test", plan.test), ("--step", plan.step),
             ("--holdout", plan.holdout))  # fmt: skip
    for name, value in spans:
        if value is not None and value % span:
            raise HarnessError(f"{name} must be a multiple of the strategy timeframe ({timeframe})")


def _load(
    setup: _Setup, base: BacktestRequest, source: BacktestSource | None, now: datetime
) -> tuple[BacktestData, BacktestOptions, str | None, SpotProxy | None]:
    if base.start >= now:
        raise BacktestError("--from is in the future; there is no history to replay yet")
    options = BacktestOptions(
        start=base.start, end=min(base.end, now), fee_bps=setup.fee_bps,
        slippage_bps=base.slippage_bps,
    )  # fmt: skip
    # Warmup terpanjang dari semua kombinasi: satu muatan data cukup untuk setiap run.
    widest = max(setup.variants, key=lambda v: v.strategy.spec.lookback).strategy
    market = source or cast("BacktestSource", command.public_source(setup.config))
    proxy = command.open_proxy(setup.config, base.price_proxy)
    cache, note = command.open_cache(setup.paths, proxy)
    hub = None if proxy is not None else command.open_hub(market)
    try:
        data = command.load_data(cache, market, widest, options, hub, proxy=proxy)
    except (MarketDataError, LookupError, ValueError) as exc:
        raise BacktestError(f"market data unavailable: {exc}") from None
    finally:
        cache.close()
    notes = "; ".join(n for n in (note, *command.source_notes(hub, proxy)) if n)
    return data, options, notes, proxy
