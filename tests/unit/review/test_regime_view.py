import json
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.domain.types import Candle
from taos.review.regime_view import read_regimes, regime_text

T0 = datetime(2026, 11, 1, tzinfo=UTC)


def _series(closes: list[Decimal], symbol: str = "BTC/USDT") -> list[Candle]:
    out: list[Candle] = []
    prev = closes[0]
    for i, close in enumerate(closes):
        high = max(prev, close) + Decimal(1)
        low = min(prev, close) - Decimal(1)
        out.append(
            Candle(
                "paper", symbol, "1h", T0 + timedelta(hours=i), prev, high, low, close, Decimal(10)
            )
        )
        prev = close
    return out


def _up(n: int = 250) -> list[Candle]:
    return _series([Decimal(100) + Decimal(i) for i in range(n)])


def _down(n: int = 250) -> list[Candle]:
    return _series([Decimal(1000) - Decimal(i) for i in range(n)])


def _range(n: int = 250) -> list[Candle]:
    return _series([Decimal(100) + Decimal(round(3 * math.sin(i))) for i in range(n)])


class FakeMarket:
    def __init__(self, data: dict[str, list[Candle] | Exception]) -> None:
        self._data = data
        self.calls: list[tuple[str, str, int]] = []

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        self.calls.append((symbol, timeframe, limit))
        found = self._data[symbol]
        if isinstance(found, Exception):
            raise found
        return found


def test_uptrend_allows_long_only() -> None:
    result = read_regimes(FakeMarket({"BTC/USDT": _up()}), ["BTC/USDT"], "1h", short_capable=True)
    [row] = result["symbols"]
    assert row["allowed"] == ["long"]
    assert row["trend"] == "up"
    assert row["ok"] is True
    assert row["close"] == "349"
    assert row["rsi"] == "100"
    assert row["atr"] is not None
    assert Decimal(row["er"]) == 1
    assert "long" in row["rationale"]


def test_downtrend_allows_short_only() -> None:
    result = read_regimes(FakeMarket({"ETH/USDT": _down()}), ["ETH/USDT"], "1h", short_capable=True)
    [row] = result["symbols"]
    assert row["allowed"] == ["short"]
    assert row["trend"] == "down"


def test_range_blocks_both_sides() -> None:
    result = read_regimes(
        FakeMarket({"BTC/USDT": _range()}), ["BTC/USDT"], "1h", short_capable=True
    )
    [row] = result["symbols"]
    assert row["allowed"] == []
    assert row["structure"] == "range"


def test_data_failure_is_fail_closed_and_marked() -> None:
    market = FakeMarket({"BTC/USDT": ValueError("boom secret-ish detail")})
    [row] = read_regimes(market, ["BTC/USDT"], "1h", short_capable=True)["symbols"]
    assert row["ok"] is False
    assert row["allowed"] == []
    assert row["error"] == "no_data"
    assert "boom" not in json.dumps(row)


def test_too_few_candles_blocks() -> None:
    [row] = read_regimes(FakeMarket({"BTC/USDT": _up(30)}), ["BTC/USDT"], "1h", short_capable=True)[
        "symbols"
    ]
    assert row["allowed"] == []


def test_unclosed_candle_is_ignored() -> None:
    candles = _up()
    last = candles[-1]
    later = last.open_time + timedelta(hours=1)
    open_candle = Candle(last.venue, last.symbol, last.timeframe, later,
                         last.close, last.close + 500, last.close, last.close + 500, Decimal(1),
                         closed=False)  # fmt: skip
    [row] = read_regimes(FakeMarket({"BTC/USDT": [*candles, open_candle]}), ["BTC/USDT"], "1h",
                         short_capable=True)["symbols"]  # fmt: skip
    assert row["close"] == "349"


def test_rejects_unknown_timeframe() -> None:
    with pytest.raises(ValueError, match="timeframe"):
        read_regimes(FakeMarket({}), [], "7m", short_capable=True)


def test_reuses_one_fetch_per_symbol_and_no_floats() -> None:
    market = FakeMarket({"BTC/USDT": _up(), "ETH/USDT": _down()})
    result = read_regimes(market, ["BTC/USDT", "ETH/USDT"], "4h", short_capable=False)
    assert [c[0] for c in market.calls] == ["BTC/USDT", "ETH/USDT"]
    assert result["timeframe"] == "4h"
    assert result["short_capable"] is False
    assert json.loads(json.dumps(result)) == result
    assert "float" not in repr({type(v).__name__ for r in result["symbols"] for v in r.values()})


def test_text_shows_sides_rationale_and_spot_note() -> None:
    market = FakeMarket({"BTC/USDT": _up(), "ETH/USDT": _range()})
    text = regime_text(read_regimes(market, ["BTC/USDT", "ETH/USDT"], "1h", short_capable=False))
    assert "BTC/USDT" in text
    assert "boleh: long" in text
    assert "ETH/USDT" in text
    assert "diblokir" in text
    assert "spot" in text.lower()


def test_text_empty_allowlist() -> None:
    text = regime_text(read_regimes(FakeMarket({}), [], "1h", short_capable=True))
    assert "allowlist kosong" in text
