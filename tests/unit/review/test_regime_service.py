"""RegimeService: cache 30 detik, single-flight, tenggat total (M1 review keamanan)."""

import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.domain.types import Candle
from taos.review.regime_service import RegimeService
from taos.review.regime_view import read_regimes

T0 = datetime(2026, 11, 1, tzinfo=UTC)


def _candles(symbol: str, n: int = 120) -> list[Candle]:
    out: list[Candle] = []
    prev = Decimal(100)
    for i in range(n):
        close = Decimal(100 + i)
        out.append(
            Candle(
                "p",
                symbol,
                "1h",
                T0 + timedelta(hours=i),
                prev,
                close + 1,
                prev - 1,
                close,
                Decimal(1),
            )
        )
        prev = close
    return out


class SlowMarket:
    """Hitung panggilan; `gate` (bila ada) menahan satu simbol sampai dilepas."""

    def __init__(self, delay_s: float = 0.0, gate: threading.Event | None = None,
                 stuck: str | None = None) -> None:  # fmt: skip
        self.calls: list[str] = []
        self._lock = threading.Lock()
        self._delay = delay_s
        self._gate = gate
        self._stuck = stuck

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        with self._lock:
            self.calls.append(symbol)
        if self._gate is not None and symbol == self._stuck:
            self._gate.wait(10)
        if self._delay:
            time.sleep(self._delay)
        return _candles(symbol)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _service(market: SlowMarket, clock: Clock | None = None, **kw: float) -> RegimeService:
    return RegimeService(market, clock=clock or time.monotonic, **kw)


def test_second_read_within_ttl_uses_the_cache() -> None:
    market = SlowMarket()
    service = _service(market, Clock())
    first = service.read(["BTC/USDT", "ETH/USDT"], "1h", short_capable=False)
    again = service.read(["BTC/USDT", "ETH/USDT"], "1h", short_capable=False)
    assert first == again
    assert market.calls == ["BTC/USDT", "ETH/USDT"]


def test_cache_expires_after_thirty_seconds_and_is_per_timeframe() -> None:
    market = SlowMarket()
    clock = Clock()
    service = _service(market, clock)
    service.read(["BTC/USDT"], "1h", short_capable=False)
    service.read(["BTC/USDT"], "4h", short_capable=False)
    assert len(market.calls) == 2
    clock.now += 29
    service.read(["BTC/USDT"], "1h", short_capable=False)
    assert len(market.calls) == 2
    clock.now += 2
    service.read(["BTC/USDT"], "1h", short_capable=False)
    assert len(market.calls) == 3


def test_single_flight_concurrent_callers_share_one_fetch() -> None:
    market = SlowMarket(delay_s=0.2)
    service = _service(market)
    results: list[dict[str, object]] = []

    def go() -> None:
        results.append(service.read(["BTC/USDT", "ETH/USDT"], "1h", short_capable=False))

    threads = [threading.Thread(target=go) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(results) == 6
    assert sorted(market.calls) == ["BTC/USDT", "ETH/USDT"]  # satu pengambilan per simbol


def test_hard_deadline_returns_in_time_with_remaining_symbols_as_no_data() -> None:
    gate = threading.Event()
    market = SlowMarket(gate=gate, stuck="BTC/USDT")
    service = _service(market, deadline_s=0.3)
    started = time.monotonic()
    result = service.read(["BTC/USDT", "ETH/USDT"], "1h", short_capable=False)
    elapsed = time.monotonic() - started
    gate.set()
    assert elapsed < 2.0
    rows = {r["symbol"]: r for r in result["symbols"]}
    assert rows["BTC/USDT"]["error"] == "no_data"
    assert rows["ETH/USDT"]["error"] == "no_data"
    assert rows["BTC/USDT"]["allowed"] == []


def test_a_later_call_while_the_worker_is_stuck_also_returns_within_the_deadline() -> None:
    gate = threading.Event()
    market = SlowMarket(gate=gate, stuck="BTC/USDT")
    service = _service(market, deadline_s=0.3)
    service.read(["BTC/USDT"], "1h", short_capable=False)
    started = time.monotonic()
    result = service.read(["ETH/USDT"], "4h", short_capable=False)
    gate.set()
    assert time.monotonic() - started < 2.0
    assert result["symbols"][0]["error"] == "no_data"


def test_partial_result_is_cached_only_briefly() -> None:
    gate = threading.Event()
    market = SlowMarket(gate=gate, stuck="BTC/USDT")
    clock = Clock()
    service = RegimeService(market, clock=clock, deadline_s=0.3, partial_ttl_s=10)
    service.read(["BTC/USDT"], "1h", short_capable=False)
    gate.set()
    time.sleep(0.1)
    clock.now += 5
    assert service.read(["BTC/USDT"], "1h", short_capable=False)["symbols"][0]["error"] == "no_data"
    clock.now += 6  # lewat 10 detik: dibaca ulang, sekarang berhasil
    assert service.read(["BTC/USDT"], "1h", short_capable=False)["symbols"][0]["ok"] is True


def test_unknown_timeframe_is_rejected() -> None:
    with pytest.raises(ValueError, match="timeframe"):
        _service(SlowMarket()).read(["BTC/USDT"], "7m", short_capable=False)


def test_read_regimes_stops_fetching_after_its_deadline() -> None:
    clock = Clock()

    class Ticking(SlowMarket):
        def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
            clock.now += 4  # tiap pengambilan memakan 4 detik
            return super().candles(symbol, timeframe, limit)

    market = Ticking()
    result = read_regimes(market, ["A/USDT", "B/USDT", "C/USDT"], "1h", short_capable=False,
                          deadline_s=6, clock=clock)  # fmt: skip
    assert market.calls == ["A/USDT", "B/USDT"]  # C dimulai setelah tenggat
    assert [r["error"] for r in result["symbols"]] == [None, None, "no_data"]
