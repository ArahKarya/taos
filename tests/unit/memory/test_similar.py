"""FR-MEM-03: fitur kondisi pasar yang deterministik dan bisa dijelaskan (tanpa LLM/embedding)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from taos.domain.types import Candle
from taos.memory.similar import MIN_CANDLES, MarketFeatures, market_features

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def series(closes: list[Decimal], *, spread: list[Decimal] | None = None) -> list[Candle]:
    spreads = spread or [D(1)] * len(closes)
    out: list[Candle] = []
    prev = closes[0]
    for i, (close, width) in enumerate(zip(closes, spreads, strict=True)):
        high, low = max(prev, close) + width, min(prev, close) - width
        out.append(Candle("binance", "BTC/USDT", "1h", T0 + timedelta(hours=i), prev, high, low,
                          close, D(1)))  # fmt: skip
        prev = close
    return out


def test_uptrend_is_up_overbought_and_near_the_high() -> None:
    features = market_features(series([D(100 + i) for i in range(100)]))

    assert features is not None
    assert (features.trend, features.rsi, features.position) == (2, 4, 2)
    assert "trend up" in features.describe()
    assert "near the 50-candle high" in features.describe()


def test_downtrend_is_down_oversold_and_near_the_low() -> None:
    features = market_features(series([D(300 - i) for i in range(100)]))

    assert features is not None
    assert (features.trend, features.rsi, features.position) == (0, 0, 0)


def test_volatility_bucket_follows_the_atr_percentile() -> None:
    flat = [D(100), D(101)] * 50
    calm_then_wild = [D(1)] * 90 + [D(6)] * 10
    wild_then_calm = [D(6)] * 90 + [D("0.1")] * 10

    high = market_features(series(flat, spread=calm_then_wild))
    low = market_features(series(flat, spread=wild_then_calm))

    assert high is not None
    assert high.volatility == 2
    assert low is not None
    assert low.volatility == 0


def test_too_little_history_gives_no_features() -> None:
    assert market_features(series([D(100 + i) for i in range(MIN_CANDLES - 1)])) is None


def test_distance_counts_bucket_steps() -> None:
    a = MarketFeatures(trend=2, rsi=3, volatility=1, position=2)

    assert a.distance(a) == 0
    assert a.distance(MarketFeatures(trend=1, rsi=3, volatility=1, position=2)) == 1
    assert a.distance(MarketFeatures(trend=0, rsi=0, volatility=0, position=0)) == 8
