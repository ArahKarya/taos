"""S3 (PRD 4, F4-6 #72): operator mengetik /kill dan /panic di Telegram.

- /kill: dalam <= 5 detik order baru ditolak dan order penambah dibatalkan, stop-loss
  (reduce_only) tetap aktif.
- /panic + konfirmasi: semua order dibatalkan dan posisi ditutup market, walau feed harga macet.
"""

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from taos.config.profile import init_profile
from taos.domain.types import OrderBook, OrderIntent, PriceQuote
from taos.gateway.commands import CommandRouter
from taos.gateway.service import GatewayService
from taos.gateway.telegram import TelegramAdapter
from taos.oms.oms import ACTIVE
from taos.rpc.handlers import DaemonControl
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.gateway.fake_telegram import OPERATOR, TOKEN, FakeTelegram
from tests.integration.test_operator import FakeSource

D = Decimal
SYMBOL = "BTC/USDT"
KILL_DEADLINE_S = 5


class FreezableSource(FakeSource):
    """Feed harga untuk agent/risk bisa macet (quote basi); book pasar tetap tersedia."""

    frozen_at: datetime | None = None

    def quote(self, symbol: str) -> PriceQuote:
        live = super().quote(symbol)
        if self.frozen_at is None:
            return live
        return PriceQuote(live.venue, symbol, live.bid, live.ask, live.last,
                          self.frozen_at, self.frozen_at)  # fmt: skip

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        return super().order_book(symbol, depth)


@pytest.fixture
def source() -> FreezableSource:
    return FreezableSource()


@pytest.fixture
def runtime(source: FreezableSource) -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    built = build_paper_runtime("demo", source=source, with_cache=False)
    yield built
    built.close()


def _service(telegram: FakeTelegram, runtime: TradingRuntime) -> GatewayService:
    adapter = TelegramAdapter(TOKEN, client=telegram.client())
    control = DaemonControl(runtime, actor="operator:telegram")
    router = CommandRouter(control, runtime.paths, allowed_user_ids=(OPERATOR,))
    return GatewayService(adapter, router, sleep=lambda _s: None)


def _say(service: GatewayService, telegram: FakeTelegram, text: str) -> str:
    telegram.message(text)
    before = len(telegram.sent)
    service.poll_once()
    return "\n".join(telegram.replies()[before:])


def _submit(runtime: TradingRuntime, **fields: Any) -> Any:
    intent = OrderIntent(venue="paper", symbol=SYMBOL, side="buy", qty=D("0.1"),
                         attached_stop_loss=D(97), **fields)  # fmt: skip
    return runtime.oms.submit(intent)


def _open_with_resting_add(runtime: TradingRuntime) -> tuple[str, str]:
    assert _submit(runtime, type="market").accepted
    resting = _submit(runtime, type="limit", limit_price=D("99.50"))
    assert resting.accepted
    stop_id = runtime.oms.journal.stop_order_id("paper", SYMBOL)
    assert stop_id is not None
    return str(resting.order_id), stop_id


def test_s3_kill_from_telegram_within_five_seconds(runtime: TradingRuntime) -> None:
    telegram = FakeTelegram()
    service = _service(telegram, runtime)
    resting_id, stop_id = _open_with_resting_add(runtime)

    started = time.monotonic()
    reply = _say(service, telegram, "/kill")
    elapsed = time.monotonic() - started

    journal = runtime.oms.journal
    assert elapsed <= KILL_DEADLINE_S
    assert "Kill switch ON" in reply
    assert journal.order(resting_id).status == "CANCELLED"  # type: ignore[union-attr]
    assert journal.order(stop_id).status in ACTIVE  # type: ignore[union-attr]  # stop tetap
    rejected = _submit(runtime, type="market")
    assert not rejected.accepted
    assert rejected.decision.failed_check == "R1"
    position = journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty > 0  # kill tidak menutup posisi


def test_s3_panic_closes_everything_while_the_feed_is_frozen(
    runtime: TradingRuntime, source: FreezableSource
) -> None:
    telegram = FakeTelegram()
    service = _service(telegram, runtime)
    _open_with_resting_add(runtime)
    source.frozen_at = datetime.now(UTC) - timedelta(minutes=10)  # feed macet 10 menit

    ask = _say(service, telegram, "/panic")
    code = ask.split("/confirm ")[1].split()[0]
    done = _say(service, telegram, f"/confirm {code}")

    journal = runtime.oms.journal
    assert "Panic ON" in done
    assert "1 position(s) closed" in done
    position = journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == 0
    assert journal.active_orders("paper") == []
    assert runtime.oms.killswitch.state().global_mode == "panic"
