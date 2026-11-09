import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos import operator
from taos.cli import app
from taos.config.profile import ProfilePaths, init_profile
from taos.domain.types import Candle, MarketRules, OrderBook, OrderIntent, PriceQuote
from taos.oms.reconcile import reconcile
from taos.runtime import build_paper_runtime, profile_lock, running_pid
from taos.venues.paper import PaperVenue

D = Decimal
SYMBOL = "BTC/USDT"
runner = CliRunner()


class FakeSource:
    """Sumber data pasar tanpa jaringan untuk runtime paper."""

    venue = "binance"

    def __init__(self) -> None:
        self.bid, self.ask = D("99.99"), D("100.01")

    def _now(self) -> datetime:
        return datetime.now(UTC)

    def quote(self, symbol: str) -> PriceQuote:
        now = self._now()
        return PriceQuote(
            "binance", symbol, self.bid, self.ask, (self.bid + self.ask) / 2, now, now
        )

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        now = self._now()
        return OrderBook("binance", symbol, ((self.bid, D(100)),), ((self.ask, D(100)),), now, now)

    def candles(
        self, symbol: str, timeframe: str, since: object = None, limit: int = 500
    ) -> list[Candle]:
        start = self._now() - timedelta(hours=limit + 1)
        return [
            Candle(
                "binance",
                symbol,
                timeframe,
                start + timedelta(hours=i),
                D(100),
                D(101),
                D(99),
                D(100),
                D(1),
            )
            for i in range(limit)
        ]

    def market_rules(self, symbol: str) -> MarketRules:
        return MarketRules(symbol, "BTC", "USDT", D("0.01"), D("0.00001"), D("0.00001"), D(5))


def _profile() -> ProfilePaths:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    return paths


def _open_position(source: FakeSource) -> None:
    runtime = build_paper_runtime("demo", source=source, with_cache=False)
    try:
        intent = OrderIntent(
            venue="paper",
            symbol=SYMBOL,
            side="buy",
            type="market",
            qty=D("0.1"),
            attached_stop_loss=D(97),
        )
        result = runtime.oms.submit(intent)
        assert result.accepted, result.reason
    finally:
        runtime.close()


def test_kill_status_resume_round_trip() -> None:
    _profile()

    operator.kill("demo")
    assert operator.status("demo").global_mode == "kill"

    operator.resume("demo")
    assert operator.status("demo").global_mode is None


def test_kill_blocks_new_orders_in_runtime() -> None:
    _profile()
    source = FakeSource()
    operator.kill("demo")

    runtime = build_paper_runtime("demo", source=source, with_cache=False)
    try:
        intent = OrderIntent(
            venue="paper",
            symbol=SYMBOL,
            side="buy",
            type="market",
            qty=D("0.1"),
            attached_stop_loss=D(97),
        )
        assert runtime.oms.submit(intent).decision.failed_check == "R1"
    finally:
        runtime.close()


def test_panic_without_running_process_executes_directly() -> None:
    _profile()
    source = FakeSource()
    _open_position(source)
    assert operator.status("demo").positions

    outcome = operator.panic("demo", source=source)

    assert outcome.delegated_to_pid is None
    assert outcome.closed == 1
    assert operator.status("demo").positions == []
    assert operator.status("demo").global_mode == "panic"


def test_panic_is_delegated_to_running_process() -> None:
    paths = _profile()
    with profile_lock(paths):  # seolah-olah `taos run` sedang berjalan
        assert running_pid(paths) == os.getpid()

        outcome = operator.panic("demo")

    assert outcome.delegated_to_pid == os.getpid()
    assert running_pid(paths) is None


def test_leftover_lock_file_is_not_a_running_process() -> None:
    paths = _profile()
    (paths.root / "run.lock").write_text("99999999", encoding="utf-8")

    assert running_pid(paths) is None


# --- CLI -----------------------------------------------------------------------------------


def test_cli_kill_status_resume() -> None:
    _profile()

    killed = runner.invoke(app, ["kill", "-p", "demo"])
    shown = runner.invoke(app, ["status", "-p", "demo", "--json"])
    refused = runner.invoke(app, ["resume", "-p", "demo"])
    resumed = runner.invoke(app, ["resume", "-p", "demo", "--yes"])

    assert killed.exit_code == 0, killed.output
    assert "Stops stay active" in killed.output
    assert json.loads(shown.output)["global_mode"] == "kill"
    assert refused.exit_code == 1
    assert "--yes" in refused.output
    assert resumed.exit_code == 0
    assert operator.status("demo").global_mode is None


def test_cli_panic_requires_confirmation() -> None:
    _profile()

    result = runner.invoke(app, ["panic", "-p", "demo"])

    assert result.exit_code == 1
    assert operator.status("demo").global_mode is None


def test_cli_panic_delegated() -> None:
    paths = _profile()
    with profile_lock(paths):
        result = runner.invoke(app, ["panic", "-p", "demo", "--yes"])

    assert result.exit_code == 0, result.output
    assert "enforces it within 1s" in result.output


def test_cli_status_text_and_venue_kill() -> None:
    _profile()

    runner.invoke(app, ["kill", "-p", "demo", "--venue", "paper"])
    result = runner.invoke(app, ["status", "-p", "demo"])

    assert "paper=kill" in result.output
    assert "not running" in result.output


def test_cli_unknown_profile() -> None:
    result = runner.invoke(app, ["kill", "-p", "ghost"])

    assert result.exit_code == 1


@pytest.mark.parametrize("command", [["status", "-p", "../x"], ["kill", "-p", "../x"]])
def test_cli_bad_profile_name(command: list[str]) -> None:
    assert runner.invoke(app, command).exit_code == 1


# --- runtime -------------------------------------------------------------------------------


class BrokenSource(FakeSource):
    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        from taos.marketdata.source import MarketDataError  # noqa: PLC0415

        raise MarketDataError("down", transient=True)

    def candles(
        self, symbol: str, timeframe: str, since: object = None, limit: int = 500
    ) -> list[Candle]:
        from taos.marketdata.source import MarketDataError  # noqa: PLC0415

        raise MarketDataError("down", transient=True)


def test_live_market_fails_closed_without_data() -> None:
    _profile()
    runtime = build_paper_runtime(
        "demo", source=BrokenSource(), with_cache=False, reconcile_on_start=False
    )
    try:
        assert runtime.market.book(SYMBOL) is None
        assert runtime.market.atr(SYMBOL) is None
    finally:
        runtime.close()


def test_live_market_caches_atr_and_candles() -> None:
    _profile()
    runtime = build_paper_runtime("demo", source=FakeSource())
    try:
        first = runtime.market.atr(SYMBOL)
        assert first == D(2)
        assert runtime.market.atr(SYMBOL) == first
        assert runtime.cache is not None
    finally:
        runtime.close()


def test_runtime_threads_start_and_stop() -> None:
    _profile()
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    try:
        runtime.start()
        assert runtime.feed.running
    finally:
        runtime.close()
    assert not runtime.feed.running


def test_runtime_requires_a_paper_venue() -> None:
    from taos.runtime import RuntimeConfigError  # noqa: PLC0415

    paths = _profile()
    paths.config.write_text(
        "venues:\n  binance: {type: ccxt, exchange: binance, market: spot}\n", encoding="utf-8"
    )

    with pytest.raises(RuntimeConfigError, match="paper"):
        build_paper_runtime("demo", source=FakeSource())


# --- regresi review silang -----------------------------------------------------------------


def test_unknown_venue_is_rejected() -> None:
    _profile()

    with pytest.raises(ValueError, match="typo"):
        operator.panic("demo", "typo", source=FakeSource())
    with pytest.raises(ValueError, match="typo"):
        operator.kill("demo", "typo")
    assert operator.status("demo").venue_modes == {}


def test_bare_resume_clears_venue_scopes_too() -> None:
    _profile()
    operator.kill("demo")
    operator.kill("demo", "paper")

    operator.resume("demo")

    status = operator.status("demo")
    assert status.global_mode is None
    assert status.venue_modes == {}


def test_cli_panic_exits_nonzero_when_positions_remain() -> None:
    _profile()
    source = FakeSource()
    _open_position(source)
    original = FakeSource.order_book

    def thin(self: FakeSource, symbol: str, depth: int = 20) -> OrderBook:
        book = original(self, symbol, depth)
        return OrderBook(
            book.venue,
            symbol,
            ((self.bid, D("0.00001")),),
            ((self.ask, D("0.00001")),),
            book.source_ts,
            book.received_ts,
        )

    FakeSource.order_book = thin  # type: ignore[method-assign]
    try:
        outcome = operator.panic("demo", source=FakeSource())
    finally:
        FakeSource.order_book = original  # type: ignore[method-assign]

    assert outcome.remaining_positions == 1


def test_profile_lock_blocks_second_owner() -> None:
    from taos.runtime import ProfileBusyError, profile_lock  # noqa: PLC0415

    paths = _profile()

    with profile_lock(paths):
        assert running_pid(paths) == os.getpid()
        with pytest.raises(ProfileBusyError), profile_lock(paths):
            pass
    assert running_pid(paths) is None


def test_live_market_candles_cache_closed_and_wrap_errors(tmp_path: Path) -> None:
    from taos.marketdata.cache import MarketCache  # noqa: PLC0415
    from taos.marketdata.source import MarketDataError  # noqa: PLC0415
    from taos.runtime import LiveMarket  # noqa: PLC0415

    source = FakeSource()
    cache = MarketCache.open(tmp_path / "market.duckdb")
    try:
        market = LiveMarket(source, object(), cache=cache)  # type: ignore[arg-type]
        rows = market.candles(SYMBOL, "1h", 5)
        assert len(rows) == 5
        window = cache.candles("binance", SYMBOL, "1h", rows[0].open_time, rows[-1].open_time)
        assert len(window) == len([c for c in rows if c.closed]) - 1

        def broken(*_args: object, **_kwargs: object) -> list[Candle]:
            raise MarketDataError("down", transient=True)

        source.candles = broken  # type: ignore[method-assign]
        with pytest.raises(ValueError, match="unavailable"):
            market.candles(SYMBOL, "1h", 5)
    finally:
        cache.close()


# --- #58: rekonsiliasi berkala dan status --------------------------------------------------


def test_runtime_runs_the_reconcile_loop() -> None:
    _profile()
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    try:
        runtime.start()
        assert runtime.reconciler.alive()
        assert runtime.syncer.alive()
    finally:
        runtime.close()
    assert not runtime.reconciler.alive()
    assert not runtime.syncer.alive()


def test_status_shows_reconciliation_mismatch() -> None:
    _profile()
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    try:
        assert isinstance(runtime.venue, PaperVenue)
        runtime.venue.seed_balance("BTC", D("0.5"))  # deposit di luar TAOS
        assert reconcile(runtime.oms) == "mismatch"
    finally:
        runtime.close()

    status = operator.status("demo")
    shown = runner.invoke(app, ["status", "-p", "demo"])

    assert status.reconciliation["paper"]["status"] == "mismatch"
    assert "0.5" in json.dumps(status.reconciliation)
    assert "reconciliation paper: mismatch" in shown.output
    assert "BTC/USDT" in shown.output
    assert "opening orders are blocked" in shown.output
