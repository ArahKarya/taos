"""`--price-proxy binance-spot`: perps BASE/QUOTE:SETTLE dihargai dari BASE/USDT di Data Hub."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.backtest.engine import BacktestError
from taos.backtest.proxy import (
    PROXY_BINANCE_SPOT,
    SpotProxy,
    parse_price_proxy,
    proxy_symbol,
    with_banner,
    with_proxy,
)
from taos.domain.types import Candle

D = Decimal
T0 = datetime(2024, 1, 1, tzinfo=UTC)
PERP = "BTC/USDC:USDC"


class FakeHub:
    def __init__(self, rows: dict[tuple[str, str], tuple[Candle, ...]]) -> None:
        self.rows = rows
        self.asked: list[tuple[str, str, str]] = []

    def slice(
        self, venue: str, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[Candle, ...] | None:
        self.asked.append((venue, symbol, timeframe))
        return self.rows.get((symbol, timeframe))

    def note(self) -> str | None:
        return "data source: local Data Hub, real market history (BTC/USDT 1h)"


def _spot(count: int, timeframe: str = "1h") -> tuple[Candle, ...]:
    prices = (D(100), D(101), D(99), D(100), D(1))
    return tuple(
        Candle("binance", "BTC/USDT", timeframe, T0 + timedelta(hours=i), *prices)
        for i in range(count)
    )


@pytest.mark.parametrize(
    ("perp", "spot"),
    [("BTC/USDC:USDC", "BTC/USDT"), ("ETH/USDC:USDC", "ETH/USDT"), ("SOL/USDT:USDT", "SOL/USDT")],
)
def test_perp_symbol_maps_to_the_binance_spot_usdt_pair(perp: str, spot: str) -> None:
    assert proxy_symbol(perp) == spot


@pytest.mark.parametrize("symbol", ["BTC/USDT", "kPEPE/USDC:USDC", "BTC", "/USDC:USDC", "BTC/:X"])
def test_non_perp_or_rescaled_symbols_are_refused(symbol: str) -> None:
    # kPEPE = 1000 PEPE di Hyperliquid: harga spot PEPE/USDT salah skala 1000x, jadi ditolak.
    with pytest.raises(BacktestError, match="price proxy"):
        proxy_symbol(symbol)


def test_parse_accepts_only_the_known_proxy() -> None:
    assert parse_price_proxy(None) is None
    assert parse_price_proxy("binance-spot") == PROXY_BINANCE_SPOT
    with pytest.raises(ValueError, match="--price-proxy"):
        parse_price_proxy("spot")


def test_load_reads_the_spot_pair_from_the_hub_and_relabels_it_as_the_perp() -> None:
    hub = FakeHub({("BTC/USDT", "1h"): _spot(3)})
    proxy = SpotProxy(hub)

    candles = proxy.load(PERP, "1h", T0, T0 + timedelta(hours=3))

    assert hub.asked == [("binance", "BTC/USDT", "1h")]
    assert [c.symbol for c in candles] == [PERP] * 3
    assert [c.close for c in candles] == [D(100)] * 3


def test_uncovered_series_fails_loudly_without_any_fallback() -> None:
    proxy = SpotProxy(FakeHub({("BTC/USDT", "1h"): _spot(3)}))

    with pytest.raises(BacktestError, match=r"Data Hub does not cover BTC/USDT 4h") as err:
        proxy.load(PERP, "4h", T0, T0 + timedelta(days=1))
    assert "taos data backfill --symbol BTC/USDT --timeframe 4h" in str(err.value)


def test_note_and_json_say_spot_proxy_without_funding_or_basis() -> None:
    proxy = SpotProxy(FakeHub({("BTC/USDT", "1h"): _spot(3)}))
    proxy.load(PERP, "1h", T0, T0 + timedelta(hours=3))

    info = proxy.to_dict()
    assert info["source"] == "binance-spot"
    assert info["series"] == [{"symbol": PERP, "proxy": "BTC/USDT", "timeframe": "1h"}]
    assert info["funding_simulated"] is False
    assert info["basis_simulated"] is False
    for text in (proxy.note(), str(info["note"])):
        assert "Binance spot" in text
        assert "funding" in text
        assert "basis" in text
        assert "NOT simulated" in text


def test_banner_goes_right_under_the_title_and_payload_gets_the_block() -> None:
    proxy = SpotProxy(FakeHub({}))

    lines = with_banner(["Title", "costs"], proxy)
    payload = with_proxy({"a": 1}, proxy)

    assert lines[0] == "Title"
    assert lines[1].startswith("PRICE PROXY:")
    assert lines[2] == "costs"
    assert payload["a"] == 1
    assert payload["price_proxy"] == proxy.to_dict()
    assert with_banner(["Title"], None) == ["Title"]
    assert with_proxy({"a": 1}, None) == {"a": 1}
