import threading

import pytest

from taos.marketdata.public_rest import RateLimiter, split_symbol


class FakeTime:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_rate_limiter_spaces_requests() -> None:
    clock = FakeTime()
    limiter = RateLimiter(0.2, monotonic=clock.monotonic, sleep=clock.sleep)

    limiter.acquire()
    limiter.acquire()
    clock.now += 0.05
    limiter.acquire()

    assert clock.sleeps == pytest.approx([0.2, 0.15])


def test_rate_limiter_does_not_wait_after_idle() -> None:
    clock = FakeTime()
    limiter = RateLimiter(0.2, monotonic=clock.monotonic, sleep=clock.sleep)
    limiter.acquire()
    clock.now += 5
    limiter.acquire()
    assert clock.sleeps == []


def test_rate_limiter_is_shared_across_threads() -> None:
    clock = FakeTime()
    limiter = RateLimiter(0.1, monotonic=clock.monotonic, sleep=clock.sleep)
    threads = [threading.Thread(target=limiter.acquire) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert clock.now == pytest.approx(100.4)


def test_split_symbol() -> None:
    assert split_symbol("btc/usdt") == ("BTC", "USDT")
    for bad in ("BTCUSDT", "/USDT", "BTC/", "BTC/USDC:USDC"):
        with pytest.raises(ValueError, match="BASE/QUOTE"):
            split_symbol(bad)
