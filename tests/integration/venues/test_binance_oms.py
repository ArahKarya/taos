"""OMS + Risk Engine di atas adapter Binance (tiruan REST): entry -> stop native -> stop terisi."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from taos.config.loader import config_hash
from taos.config.schema import TaosConfig
from taos.domain.types import OrderIntent
from taos.journal import db
from taos.oms.journal import OmsJournal
from taos.oms.market import StaticMarket
from taos.oms.oms import Oms
from taos.oms.reconcile import reconcile
from taos.oms.snapshot_builder import SnapshotBuilder
from taos.risk.engine import RiskEngine
from taos.risk.killswitch import KillSwitchStore
from taos.risk.snapshot import RiskLimits
from taos.venues.binance import BinanceVenue
from tests.integration.oms.stack import Book, Clock
from tests.integration.venues.fake_binance import FakeBinance

D = Decimal
SYMBOL = "BTC/USDT"


def _oms(tmp_path: Path, fake: FakeBinance) -> tuple[Oms, Clock, StaticMarket]:
    clock = Clock(datetime(2026, 11, 8, 3, 0, tzinfo=UTC))
    config = TaosConfig.model_validate({
        "equity_allocation": "1000", "mode": "live_micro",
        "venues": {"binance": {"type": "ccxt", "exchange": "binance"}},
        "risk": {"allowlist": {"binance": [SYMBOL]}},
    })  # fmt: skip
    conn = db.open_database(tmp_path / "trades.db", "trades", check_same_thread=False)
    venue = BinanceVenue("binance", fake, (SYMBOL,))
    book = Book(clock, bid=D("99.99"), ask=D("100.01"))
    market = StaticMarket({SYMBOL: book.quote()}, {SYMBOL: book.order_book(SYMBOL)}, {SYMBOL: D(2)})
    journal = OmsJournal(conn, clock=clock)
    killswitch = KillSwitchStore(conn, clock=clock)
    builder = SnapshotBuilder(
        config=config, venue=venue, venue_kind="ccxt", journal=journal, market=market,
        killswitch=killswitch, fee_rate=D("0.001"), clock=clock,
    )  # fmt: skip
    engine = RiskEngine(RiskLimits.from_config(config), config_hash=config_hash(config))
    oms = Oms(profile="demo", venue=venue, engine=engine, journal=journal, builder=builder,
              killswitch=killswitch, clock=clock)  # fmt: skip
    assert reconcile(oms) == "ok"
    return oms, clock, market


def test_live_micro_entry_gets_a_native_stop_and_the_stop_closes_it(tmp_path: Path) -> None:
    fake = FakeBinance()
    oms, _clock, _market = _oms(tmp_path, fake)

    result = oms.submit(OrderIntent(
        venue="binance", symbol=SYMBOL, side="buy", type="market", qty=D("0.06"),
        attached_stop_loss=D("97.00"),
    ))  # fmt: skip

    assert result.accepted, result.reason
    position = oms.journal.position("binance", SYMBOL)
    assert position is not None
    assert position.qty == D("0.05994")
    assert position.stop_mode == "native"
    stop = fake.posted[-1]
    assert stop["type"] == "STOP_LOSS_LIMIT"
    assert stop["quantity"] == "0.05994"

    fake.trigger_stops("96.50")
    oms.sync()

    assert oms.journal.position("binance", SYMBOL).qty == 0  # type: ignore[union-attr]
    assert reconcile(oms) in {"ok", "dust_only"}


def test_live_micro_order_cap_is_enforced(tmp_path: Path) -> None:
    oms, _clock, _market = _oms(tmp_path, FakeBinance())

    # 0.2 BTC x 100 = 20 USD > max_micro_order_usd 15 (R8 di live_micro).
    result = oms.submit(OrderIntent(
        venue="binance", symbol=SYMBOL, side="buy", type="market", qty=D("0.2"),
        attached_stop_loss=D("97.00"),
    ))  # fmt: skip

    assert not result.accepted
    assert result.reason.startswith("R8")
