"""`taos backtest <skill> --profile <p> --from --to`: muat strategi profil, isi cache, putar.

Strategi status apa pun (termasuk `draft`) boleh di-backtest: justru di sinilah strategi diuji
sebelum diaktifkan. Batas risiko, venue paper, dan modal awal diambil dari config profil.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol, cast

import duckdb
from pydantic import ValidationError

from taos.backtest.data import load_history
from taos.backtest.edge import EdgeOptions, edge_line
from taos.backtest.edge_command import assess_run, record_plan
from taos.backtest.engine import BacktestError, run_backtest
from taos.backtest.market import ATR_PERIOD, ATR_TIMEFRAME
from taos.backtest.overfit import overfit_for_run, overfit_line
from taos.backtest.proxy import SpotProxy, with_banner, with_proxy
from taos.backtest.report import render
from taos.backtest.results import BacktestData, BacktestOptions, BacktestResult
from taos.backtest.trial_log import TrialLogError
from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, ProfilePaths, profile_paths
from taos.config.schema import TaosConfig
from taos.datahub.history import HubHistory
from taos.datahub.names import SOURCE_BINANCE, hub_root
from taos.datahub.store import HubStore
from taos.domain.types import Candle, MarketRules
from taos.marketdata.cache import MarketCache
from taos.marketdata.source import MarketDataError, timeframe_delta
from taos.obs.logging import configure_logging, shutdown_logging
from taos.runtime import RuntimeConfigError, paper_venue_name, public_source
from taos.skills.loader import Strategy, load_strategies
from taos.skills.runner import FETCH_FACTOR
from taos.skills.schema import StrategySpec


class BacktestSource(Protocol):
    venue: str

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]: ...

    def market_rules(self, symbol: str) -> MarketRules: ...


@dataclass(frozen=True)
class BacktestRequest:
    profile: str
    strategy: str
    start: datetime
    end: datetime
    timeframe: str | None = None
    fee_bps: Decimal = Decimal(10)
    slippage_bps: Decimal = Decimal(5)
    # U4b (B62): job web "backtest versi ini" memuat strategi dari folder skills sementara.
    skills_dir: Path | None = None
    # `--price-proxy binance-spot`: perps dihargai dari Binance spot di Data Hub (`proxy.py`).
    price_proxy: str | None = None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def backtest_profile(  # noqa: PLR0913 - permintaan + keluaran yang bisa diganti test
    request: BacktestRequest,
    *,
    source: BacktestSource | None = None,
    write: Callable[[str], None] = print,
    as_json: bool = False,
    now: Callable[[], datetime] = _utcnow,
    edge: EdgeOptions | None = None,
) -> int:
    edge = edge or EdgeOptions()
    try:
        paths, config, strategy = prepare(request)
    except BacktestError as exc:
        write(f"Error: {exc}")
        return 1
    configure_logging(paths.logs)
    try:
        # Sumber yang sama dengan `taos run`: profil perps memakai riwayat Hyperliquid (#115).
        market_source = source or cast("BacktestSource", public_source(config))
        proxy = open_proxy(config, request.price_proxy)
        result, data = _execute(paths, config, strategy, request, source=market_source, now=now(),
                                proxy=proxy)  # fmt: skip
        sig, plan = assess_run(paths, strategy, result, data, timeframe=request.timeframe,
                               edge=edge)  # fmt: skip
        overfit = overfit_for_run(result, sig)
        record_plan(paths, plan, edge, now)
    except (BacktestError, RuntimeConfigError, TrialLogError) as exc:
        write(f"Error: {exc}")
        return 1
    finally:
        shutdown_logging()
    if as_json:
        payload = {
            **result.to_dict(),
            "significance": sig.to_dict(),
            "trial": plan.to_dict(),
            "overfit": overfit.to_dict(),
        }
        write(json.dumps(with_proxy(payload, proxy), ensure_ascii=False, indent=2))
    else:
        lines = [*render(result, config.base_currency), edge_line(sig), overfit_line(overfit)]
        for line in with_banner(lines, proxy):
            write(line)
    return 0


def prepare(request: BacktestRequest) -> tuple[ProfilePaths, TaosConfig, Strategy]:
    if request.start >= request.end:
        raise BacktestError("--from must be before --to")
    try:
        paths = profile_paths(request.profile)
    except ProfileError as exc:
        raise BacktestError(str(exc)) from None
    if not paths.config.exists():
        raise BacktestError(f"profile '{request.profile}' not found")
    try:
        config = load_config(paths.config)
    except ConfigError as exc:
        raise BacktestError(str(exc)) from None
    strategy = _find_strategy(request.skills_dir or paths.skills, request.strategy)
    if request.timeframe is not None:
        strategy = _with_timeframe(strategy, request.timeframe)
    return paths, config, strategy


def _find_strategy(skills: Path, name: str) -> Strategy:
    report = load_strategies(skills)
    for strategy in report.strategies:
        if strategy.spec.name == name:
            return strategy
    for path, error in report.errors:
        if path.parent.name == name:
            raise BacktestError(f"strategy '{name}' is invalid: {error}")
    raise BacktestError(f"strategy '{name}' not found in {skills}")


def _with_timeframe(strategy: Strategy, timeframe: str) -> Strategy:
    try:
        spec = StrategySpec.model_validate({**strategy.spec.model_dump(), "timeframe": timeframe})
    except ValidationError as exc:
        raise BacktestError(f"--timeframe: {exc.errors()[0]['msg']}") from None
    return replace(strategy, spec=spec)


def _execute(  # noqa: PLR0913 - tahapan satu run
    paths: ProfilePaths,
    config: TaosConfig,
    strategy: Strategy,
    request: BacktestRequest,
    *,
    source: BacktestSource,
    now: datetime,
    proxy: SpotProxy | None = None,
) -> tuple[BacktestResult, BacktestData]:
    if request.start >= now:
        raise BacktestError("--from is in the future; there is no history to replay yet")
    end = min(request.end, now)
    options = BacktestOptions(
        start=request.start, end=end, fee_bps=request.fee_bps, slippage_bps=request.slippage_bps
    )
    cache, note = open_cache(paths, proxy)
    hub = None if proxy is not None else open_hub(source)
    try:
        data = load_data(cache, source, strategy, options, hub, proxy=proxy)
    except (MarketDataError, LookupError, ValueError) as exc:
        raise BacktestError(f"market data unavailable: {exc}") from None
    finally:
        cache.close()
    result = run_backtest(strategy, config, data, options)
    notes = (*result.notes, *([note] if note else []), *source_notes(hub, proxy))
    return replace(result, notes=notes), data


def open_cache(
    paths: ProfilePaths, proxy: SpotProxy | None = None
) -> tuple[MarketCache, str | None]:
    if proxy is not None:
        return MarketCache.in_memory(), None  # proxy tidak membaca/menulis cache bursa
    try:
        return MarketCache.open(paths.market_db), None
    except duckdb.IOException:
        # `taos run` memegang market.duckdb (satu penulis): backtest memakai cache sementara.
        note = "market cache is in use by another process; history was not saved"
        return MarketCache.in_memory(), note


def open_hub(source: BacktestSource) -> HubHistory | None:
    """Data Hub hanya untuk sumber Binance spot (data pasar nyata, juga untuk profil testnet)."""
    return HubHistory(HubStore(hub_root())) if source.venue == SOURCE_BINANCE else None


def open_proxy(config: TaosConfig, price_proxy: str | None) -> SpotProxy | None:
    """Proxy harga hanya bila diminta, dan hanya untuk profil yang venue paper-nya perps."""
    if price_proxy is None:
        return None
    venue = config.venues[paper_venue_name(config)]
    if venue.market != "perp":
        raise BacktestError(
            f"--price-proxy {price_proxy} is only for perp profiles (paper venue market: perp)"
        )
    return SpotProxy(HubHistory(HubStore(hub_root())))


def source_notes(hub: HubHistory | None, proxy: SpotProxy | None) -> tuple[str, ...]:
    if proxy is None:
        return (source_note(hub),)
    return tuple(n for n in (proxy.note(), proxy.source_note()) if n)


def source_note(hub: HubHistory | None) -> str:
    """Catatan hasil: dari mana riwayat berasal (hub lokal atau API publik bursa)."""
    return (hub.note() if hub is not None else None) or (
        "data source: exchange public API (market cache)"
    )


def load_data(  # noqa: PLR0913 - sumber riwayat: cache/hub atau proxy
    cache: MarketCache,
    source: BacktestSource,
    strategy: Strategy,
    options: BacktestOptions,
    hub: HubHistory | None = None,
    *,
    proxy: SpotProxy | None = None,
) -> BacktestData:
    spec = strategy.spec

    def load(symbol: str, timeframe: str, start: datetime) -> tuple[Candle, ...]:
        if proxy is not None:  # tanpa cadangan: hub tak menutupi = galat, bukan API bursa
            return proxy.load(symbol, timeframe, start, options.end)
        return load_history(cache, source, symbol, timeframe, start=start, end=options.end,
                            hub=hub)  # fmt: skip

    warmup = timeframe_delta(spec.timeframe) * spec.lookback * FETCH_FACTOR
    atr_warmup = timeframe_delta(ATR_TIMEFRAME) * (ATR_PERIOD * 3 + 1)
    series: dict[tuple[str, str], tuple[Candle, ...]] = {}
    rules: dict[str, MarketRules] = {}
    if spec.timeframe == ATR_TIMEFRAME:
        warmup = max(warmup, atr_warmup)
    for symbol in spec.symbols:
        rules[symbol] = source.market_rules(symbol)
        series[(symbol, spec.timeframe)] = load(symbol, spec.timeframe, options.start - warmup)
        if spec.timeframe != ATR_TIMEFRAME:
            series[(symbol, ATR_TIMEFRAME)] = load(
                symbol, ATR_TIMEFRAME, options.start - atr_warmup
            )
    return BacktestData(series, rules)


def parse_day(value: str) -> datetime:
    """Tanggal `YYYY-MM-DD` (atau ISO lengkap) sebagai waktu UTC."""
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
