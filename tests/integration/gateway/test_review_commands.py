"""`/trade_review` dan `/market_regime`: perintah operator hanya-baca lewat gateway Telegram."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from taos.config.profile import init_profile
from taos.domain.types import Candle
from taos.gateway.commands import HELP, CommandRouter
from taos.gateway.service import GatewayService
from taos.gateway.telegram import TelegramAdapter
from taos.rpc.handlers import DaemonControl
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.gateway.fake_telegram import OPERATOR, TOKEN, FakeTelegram
from tests.integration.test_operator import FakeSource
from tests.unit.review.seed import add_trade

D = Decimal


class _TrendSource(FakeSource):
    def candles(
        self, symbol: str, timeframe: str, since: object = None, limit: int = 500
    ) -> list[Candle]:
        start = datetime.now(UTC) - timedelta(hours=limit + 1)
        return [
            Candle("binance", symbol, timeframe, start + timedelta(hours=i),
                   D(100 + i), D(102 + i), D(99 + i), D(101 + i), D(1))
            for i in range(limit)
        ]  # fmt: skip


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    built = build_paper_runtime("demo", source=_TrendSource(), with_cache=False)
    yield built
    built.close()


def _service(telegram: FakeTelegram, runtime: TradingRuntime, now: list[float]) -> GatewayService:
    adapter = TelegramAdapter(TOKEN, client=telegram.client(), sleep=lambda _s: None)
    router = CommandRouter(DaemonControl(runtime), runtime.paths, allowed_user_ids=(OPERATOR,),
                           clock=lambda: now[0])  # fmt: skip
    return GatewayService(adapter, router, sleep=lambda _s: None)


def _say(service: GatewayService, telegram: FakeTelegram, text: str, **kw: Any) -> str:
    telegram.message(text, **kw)
    before = len(telegram.sent)
    service.poll_once()
    return "\n".join(telegram.replies()[before:])


def _now() -> list[float]:
    import time  # noqa: PLC0415

    return [time.time()]


def test_trade_review_empty_state(runtime: TradingRuntime) -> None:
    telegram = FakeTelegram()
    service = _service(telegram, runtime, _now())
    assert _say(service, telegram, "/trade_review") == "Belum ada trade tertutup di profil ini."


def test_trade_review_with_trades(runtime: TradingRuntime) -> None:
    add_trade(runtime.oms.journal.connection, pnl="10", exit_price="110", stop="95")
    add_trade(runtime.oms.journal.connection, opened_min=300, pnl="-5", exit_price="95")
    telegram = FakeTelegram()
    reply = _say(_service(telegram, runtime, _now()), telegram, "/trade_review")
    assert "Tinjauan trade: 2 terakhir" in reply
    assert "win rate 50" in reply
    assert "ema-trend" in reply
    assert "BTC/USDT" in reply
    assert TOKEN not in reply


def test_trade_review_limit_argument_and_bad_argument(runtime: TradingRuntime) -> None:
    for i in range(3):
        add_trade(runtime.oms.journal.connection, opened_min=i * 200)
    telegram = FakeTelegram()
    service = _service(telegram, runtime, _now())
    assert "2 terakhir" in _say(service, telegram, "/trade_review 2")
    assert "Refused" in _say(service, telegram, "/trade_review abc")
    assert "Refused" in _say(service, telegram, "/trade_review 0")
    assert "Refused" in _say(service, telegram, "/trade_review 9999")


def test_market_regime_reading(runtime: TradingRuntime) -> None:
    telegram = FakeTelegram()
    reply = _say(_service(telegram, runtime, _now()), telegram, "/market_regime")
    assert "Regime pasar" in reply
    assert "BTC/USDT" in reply
    assert "boleh: long" in reply
    assert "RSI" in reply
    assert "ATR" in reply
    assert "spot" in reply.lower()  # venue paper bukan perp


def test_market_regime_timeframe_argument(runtime: TradingRuntime) -> None:
    telegram = FakeTelegram()
    now = _now()
    service = _service(telegram, runtime, now)
    assert "timeframe 4h" in _say(service, telegram, "/market_regime 4h")
    now[0] += 60
    assert "Refused" in _say(service, telegram, "/market_regime 7x")


def test_market_regime_is_rate_limited(runtime: TradingRuntime) -> None:
    now = _now()
    telegram = FakeTelegram()
    service = _service(telegram, runtime, now)
    assert "Regime pasar" in _say(service, telegram, "/market_regime")
    assert "tunggu" in _say(service, telegram, "/market_regime").lower()
    now[0] += 30
    assert "Regime pasar" in _say(service, telegram, "/market_regime")


def test_bot_suffix_and_stranger_and_help(runtime: TradingRuntime) -> None:
    telegram = FakeTelegram()
    service = _service(telegram, runtime, _now())
    assert "Belum ada trade" in _say(service, telegram, "/trade_review@arah_ai_bot")
    assert _say(service, telegram, "/trade_review", user=4242) == ""
    assert _say(service, telegram, "/market_regime", user=4242) == ""
    assert "/trade_review" in HELP
    assert "/market_regime" in HELP


def test_commands_do_not_write(runtime: TradingRuntime) -> None:
    add_trade(runtime.oms.journal.connection)
    conn = runtime.oms.journal.connection
    before = conn.total_changes
    telegram = FakeTelegram()
    service = _service(telegram, runtime, _now())
    _say(service, telegram, "/trade_review")
    _say(service, telegram, "/market_regime")
    assert conn.total_changes == before
