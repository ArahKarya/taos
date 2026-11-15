"""`taos report --profile <p> [--strategy s] [--since] [--json]` (F2-10, FR-EVAL-01..03).

Metrik dari journal: trade selesai (`trades`), fee (`fills`), biaya LLM (`llm_costs`), dan kurva
ekuitas (`pnl_snapshots`). Baseline butuh data pasar: buy & hold atas simbol dan periode yang sama,
serta versi `script` dari strategi yang sama lewat backtest (pendekatan atas "berdampingan di
paper"). Tanpa data pasar, baseline ditandai n/a; laporan tetap jadi.
"""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal

import duckdb

from taos.backtest.command import BacktestSource, load_data, open_cache, open_hub
from taos.backtest.data import load_history
from taos.backtest.engine import BacktestError, run_backtest
from taos.backtest.results import BacktestOptions
from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, ProfilePaths, profile_paths
from taos.config.schema import TaosConfig
from taos.eval import journal as ej
from taos.eval import live_significance as ls
from taos.eval.live_significance import LiveSignificance
from taos.eval.metrics import EquityPoint, Metrics, buy_and_hold_pct, compute_metrics
from taos.eval.significance import Significance
from taos.live_runtime import live_venue_name
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.source import MarketDataError
from taos.runtime import (
    PAPER_FEE_BPS,
    RuntimeConfigError,
    paper_venue_name,
    venue_public_source,
)
from taos.skills.loader import Strategy, load_strategies

_BPS = Decimal(10_000)


class ReportError(Exception):
    """Laporan tidak bisa dibuat (profil/journal tidak ada)."""


@dataclass(frozen=True)
class ReportRequest:
    profile: str
    strategy: str | None = None
    since: datetime | None = None
    baselines: bool = True
    significance: bool = True  # Q1 §3.1: edge vs entry acak per strategi


@dataclass(frozen=True)
class Report:
    profile: str
    strategy: str | None
    since: datetime
    until: datetime
    metrics: Metrics
    open_trades: int
    unpriced_llm_calls: int
    buy_and_hold_pct: Decimal | None
    script_return_pct: Decimal | None
    by_strategy: tuple[ej.CostLine, ...]
    notes: tuple[str, ...]
    # Q1 (B64): (strategi, signifikansi live); None = tidak bisa dihitung (alasan di `notes`).
    significance: tuple[tuple[str, LiveSignificance | None], ...] = ()
    edge_window: str = f"{ls.WINDOW_DAYS} days"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def report_profile(
    request: ReportRequest,
    *,
    write: Callable[[str], None] = print,
    as_json: bool = False,
    source: BacktestSource | None = None,
    now: Callable[[], datetime] = _utcnow,
) -> int:
    try:
        report = build_report(request, source=source, now=now())
    except ReportError as exc:
        write(f"Error: {exc}")
        return 1
    if as_json:
        write(json.dumps(report_to_dict(report), ensure_ascii=False, indent=2))
    else:
        for line in render_report(report):
            write(line)
    return 0


def build_report(request: ReportRequest, *, source: BacktestSource | None, now: datetime) -> Report:
    paths, config = _load(request.profile)
    if not paths.trades_db.exists():
        raise ReportError(f"profile '{paths.name}' has no trading journal yet")
    # as_uri: path dengan spasi, '?', '#', atau '%' tetap utuh di URI read-only (review #51).
    conn = sqlite3.connect(f"{paths.trades_db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        since = request.since or ej.first_activity(conn)
        if since is None:
            raise ReportError("no trading activity recorded yet; run: taos run --profile …")
        report = _from_journal(conn, config, request, since=since, until=now)
    except sqlite3.Error as exc:
        raise ReportError(
            f"cannot read the trading journal ({exc}); if TAOS was just upgraded, start"
            f" `taos run --profile {paths.name}` once to migrate it"
        ) from None
    finally:
        conn.close()
    if request.significance:
        report = _with_significance(report, request, now)
    if not request.baselines:
        return report
    return _with_baselines(report, paths, config, source)


def _load(profile: str) -> tuple[ProfilePaths, TaosConfig]:
    try:
        paths = profile_paths(profile)
    except ProfileError as exc:
        raise ReportError(str(exc)) from None
    if not paths.config.exists():
        raise ReportError(f"profile '{profile}' not found")
    try:
        return paths, load_config(paths.config)
    except ConfigError as exc:
        raise ReportError(str(exc)) from None


def _from_journal(
    conn: sqlite3.Connection,
    config: TaosConfig,
    request: ReportRequest,
    *,
    since: datetime,
    until: datetime,
) -> Report:
    name = request.strategy
    trades = ej.closed_trades(conn, since=since, strategy=name)
    snapshots = ej.equity_curve(conn, since=since)
    start = snapshots[0].equity if snapshots else config.equity_allocation
    if name is None and snapshots:
        curve = snapshots
    else:
        # Kurva per strategi: ekuitas awal ditambah PnL trade strategi itu saat ditutup.
        curve = [EquityPoint(since, start)]
        for trade in trades:
            curve.append(EquityPoint(trade.closed_at, curve[-1].equity + trade.pnl))
    cost, unpriced = ej.llm_cost(conn, since=since, strategy=name)
    metrics = compute_metrics(
        curve,
        [t.pnl for t in trades],
        fees=ej.fees(conn, since=since, strategy=name),
        llm_cost=cost,
    )
    notes: list[str] = []
    if name is not None:
        notes.append(
            "strategy equity curve is built from closed trades only (drawdown and Sharpe are"
            " approximate; return is relative to the whole account)"
        )
    elif not snapshots:
        notes.append("no pnl snapshots in the period; equity from trades")
    return Report(
        profile=request.profile,
        strategy=name,
        since=since,
        until=until,
        metrics=metrics,
        open_trades=ej.open_trade_count(conn, strategy=name),
        unpriced_llm_calls=unpriced,
        buy_and_hold_pct=None,
        script_return_pct=None,
        by_strategy=tuple(ej.by_strategy(conn, since=since)) if name is None else (),
        notes=tuple(notes),
    )


# --- edge vs acak (Q1 §3.1, B64) ------------------------------------------------------------


def _with_significance(report: Report, request: ReportRequest, now: datetime) -> Report:
    names = [report.strategy] if report.strategy else [
        line.strategy for line in report.by_strategy if line.strategy
    ]  # fmt: skip
    found: list[tuple[str, LiveSignificance | None]] = []
    notes = list(report.notes)
    for name in names:
        try:
            found.append((name, ls.evaluate(request.profile, name, now=now, since=request.since)))
        except Exception as exc:  # review M5: Q1 hanya ukuran, laporan tetap jadi
            found.append((name, None))
            notes.append(f"edge vs random for {name} unavailable: {type(exc).__name__}: {exc}")
    window = f"since {_when(request.since)}" if request.since else report.edge_window
    return replace(report, significance=tuple(found), notes=tuple(notes), edge_window=window)


def edge_text(sig: Significance) -> str:
    """Satu ringkasan seperti baris backtest (§2); `insufficient` tidak menampilkan p."""
    tail = f"{sig.trades} trades / {sig.episodes} episodes"
    if sig.status == "insufficient":
        return f"insufficient: not enough data · {tail}"
    shown = sig.to_dict()
    adjusted = (
        f" (adjusted for {sig.trials} configs: {shown['p_adjusted']})" if sig.trials > 1 else ""
    )
    return f"p={shown['p_value']}{adjusted} → {sig.status} · {tail}"


def edge_lines(name: str, live: LiveSignificance | None, window: str) -> list[str]:
    head = f"Edge vs random · {name}"
    if live is None:
        return [f"{head}: unavailable (see notes)"]
    if live.all is None and live.recent is None:
        return [f"{head}: no closed trades yet"]
    lines: list[str] = []
    notes: list[str] = []
    labels = (
        (f"all ({window})", live.all),
        (f"recent (last {ls.RECENT_TRADES} trades)", live.recent),
    )
    for label, sig in labels:
        lines.append(f"{head} · {label}: {'no closed trades' if sig is None else edge_text(sig)}")
        notes.extend(n for n in (sig.notes if sig else ()) if n not in notes)
    return lines + [f"  note: {note}" for note in notes]


# --- baseline (FR-EVAL-01) -------------------------------------------------------------------

_BASELINE_ERRORS = (
    MarketDataError, LookupError, ValueError, ArithmeticError, OSError, BacktestError,
    RuntimeConfigError, duckdb.Error,
)  # fmt: skip


def _with_baselines(
    report: Report, paths: ProfilePaths, config: TaosConfig, source: BacktestSource | None
) -> Report:
    try:
        market = source or _baseline_source(config)
        strategy = _strategy(paths, report.strategy) if report.strategy else None
        if strategy is not None:
            return _script_baseline(report, paths, config, market, strategy)
        if report.strategy is not None:
            note = f"strategy files for {report.strategy} not found; script baseline skipped"
            report = replace(report, notes=(*report.notes, note))
        return _hold_baseline(report, paths, config, market)
    except _BASELINE_ERRORS as exc:
        note = f"baselines unavailable: {type(exc).__name__}: {exc}"
        return replace(report, notes=(*report.notes, note))


def _baseline_source(config: TaosConfig) -> BacktestSource:
    """Pasar yang sama dengan venue profil (B50), lewat sumber publik yang sama dengan runtime:
    perps → Hyperliquid (simbol `BTC/USDC:USDC` ditolak Binance), spot → bursanya. DEX tetap
    memakai candle acuan Binance (quote DEX tidak punya riwayat candle)."""
    name = paper_venue_name(config) if config.mode == "paper" else live_venue_name(config)
    venue = config.venues[name]
    if venue.chain is not None:
        return BinancePublicSource(
            base_url=config.marketdata.base_url or "https://data-api.binance.vision"
        )
    return venue_public_source(config, venue, clock=_utcnow)


def _strategy(paths: ProfilePaths, name: str) -> Strategy | None:
    return next((s for s in load_strategies(paths.skills).strategies if s.spec.name == name), None)


def _options(report: Report) -> BacktestOptions:
    return BacktestOptions(start=report.since, end=report.until, fee_bps=PAPER_FEE_BPS)


def _script_baseline(
    report: Report,
    paths: ProfilePaths,
    config: TaosConfig,
    market: BacktestSource,
    strategy: Strategy,
) -> Report:
    """Versi script strategi yang sama atas periode yang sama, plus buy & hold simbolnya."""
    options = _options(report)
    cache, note = open_cache(paths)
    try:
        data = load_data(cache, market, strategy, options, open_hub(market))
    finally:
        cache.close()
    result = run_backtest(strategy, config, data, options)
    notes = (*report.notes, *([note] if note else []))
    return replace(
        report,
        buy_and_hold_pct=result.buy_and_hold_pct,
        script_return_pct=result.metrics.net_return_pct,
        notes=notes,
    )


def _hold_baseline(
    report: Report, paths: ProfilePaths, config: TaosConfig, market: BacktestSource
) -> Report:
    venue = paper_venue_name(config) if config.mode == "paper" else live_venue_name(config)
    symbols = config.risk.allowlist.get(venue, ())
    cache, note = open_cache(paths)
    hub = open_hub(market)
    prices: list[tuple[Decimal, Decimal]] = []
    try:
        for symbol in symbols:
            rows = load_history(
                cache, market, symbol, "1h", start=report.since, end=report.until, hub=hub
            )
            if rows:
                prices.append((rows[0].open, rows[-1].close))
    finally:
        cache.close()
    held = buy_and_hold_pct(prices, fee_rate=PAPER_FEE_BPS / _BPS)
    notes = (*report.notes, *([note] if note else []))
    return replace(report, buy_and_hold_pct=held, notes=notes)


# --- tampilan --------------------------------------------------------------------------------


def render_report(report: Report) -> list[str]:
    m = report.metrics
    scope = f"strategy {report.strategy}" if report.strategy else "all trading"
    lines = [
        f"Report {report.profile} · {scope} · {_when(report.since)} → {_when(report.until)}",
        f"Return {fmt_pct(m.net_return_pct)} after fees and LLM cost · "
        f"max drawdown {fmt_pct(m.max_drawdown_pct)} · Sharpe {fmt_num(m.sharpe)}",
        f"Baselines: buy & hold {fmt_pct(report.buy_and_hold_pct)} · "
        f"script version {fmt_pct(report.script_return_pct)}",
        f"Trades: {m.trades} closed, {report.open_trades} open · win rate {fmt_pct(m.win_rate_pct)}"
        f" · expectancy {fmt_num(m.expectancy)}",
        f"Fees {fmt_num(m.fees)} · LLM cost {fmt_num(m.llm_cost)} USD"
        f" ({fmt_num(m.llm_cost_per_trade)} per trade)",
    ]
    if report.unpriced_llm_calls:
        lines.append(f"LLM calls without pricing: {report.unpriced_llm_calls} (not in the total)")
    for line in report.by_strategy:
        label = line.strategy or "(no strategy: chat/operator)"
        lines.append(
            f"  {label}: {line.trades} trades · pnl {fmt_num(line.pnl)}"
            f" · LLM {fmt_num(line.llm_cost)}"
        )
    for name, live in report.significance:
        lines.extend(edge_lines(name, live, report.edge_window))
    lines.extend(f"Note: {note}" for note in report.notes)
    return lines


def report_to_dict(report: Report) -> dict[str, object]:
    m = report.metrics
    return {
        "profile": report.profile,
        "strategy": report.strategy,
        "since": report.since.isoformat(),
        "until": report.until.isoformat(),
        "metrics": {
            "start_equity": _s(m.start_equity),
            "end_equity": _s(m.end_equity),
            "net_return_pct": _s(m.net_return_pct),
            "max_drawdown_pct": _s(m.max_drawdown_pct),
            "sharpe": _s(m.sharpe),
            "trades": m.trades,
            "wins": m.wins,
            "win_rate_pct": _s(m.win_rate_pct),
            "expectancy": _s(m.expectancy),
            "fees": _s(m.fees),
            "llm_cost": _s(m.llm_cost),
            "llm_cost_per_trade": _s(m.llm_cost_per_trade),
        },
        "open_trades": report.open_trades,
        "unpriced_llm_calls": report.unpriced_llm_calls,
        "baselines": {
            "buy_and_hold_pct": _s(report.buy_and_hold_pct),
            "script_return_pct": _s(report.script_return_pct),
        },
        "by_strategy": [
            {
                "strategy": c.strategy,
                "trades": c.trades,
                "pnl": _s(c.pnl),
                "llm_cost": _s(c.llm_cost),
            }
            for c in report.by_strategy
        ],
        "significance": {
            name: None if live is None else live.to_dict() for name, live in report.significance
        },
        "notes": list(report.notes),
    }


def _when(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M")


def fmt_num(value: Decimal | None) -> str:
    return "n/a" if value is None else format(value.quantize(Decimal("0.01")), "f")


def fmt_pct(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{value.quantize(Decimal('0.01'))}%"


def _s(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")
