"""Review #136 M1: jalur laju berbobot (item JSON-RPC) dan budget RPC publik Base."""

import pytest

from taos.marketdata.dex_budget import LaneExhaustedError, RateLane
from taos.marketdata.evm_rpc import BASE_RPC_BUDGET
from taos.marketdata.jupiter_budget import JUPITER_BUDGET

PROVIDER_LIMIT_PER_S = 25  # diukur review #136: mainnet.base.org ~25 item/s


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_weighted_lane_counts_items_not_requests() -> None:
    clock = Clock()
    lane = RateLane(10, 1.0, clock, lambda _s: None)

    lane.acquire(blocking=False, weight=5)
    lane.acquire(blocking=False, weight=5)
    with pytest.raises(LaneExhaustedError, match=r"retry in 1\.0s"):
        lane.acquire(blocking=False, weight=1)
    clock.now = 1.0
    lane.acquire(blocking=False, weight=5)


def test_blocking_lane_waits_until_enough_items_expire() -> None:
    clock = Clock()
    sleeps: list[float] = []
    lane = RateLane(10, 1.0, clock, sleeps.append)
    lane.acquire(blocking=True, weight=6)
    clock.now = 0.4
    lane.acquire(blocking=True, weight=4)

    lane.acquire(blocking=True, weight=5)  # 5 item tertua (t=0) harus keluar: tunggu sampai t=1

    assert sleeps == [pytest.approx(0.6)]


def test_request_heavier_than_the_lane_is_refused() -> None:
    lane = RateLane(10, 1.0, Clock(), lambda _s: None)

    with pytest.raises(LaneExhaustedError, match="never fit"):
        lane.acquire(blocking=True, weight=11)


def test_base_budget_stays_under_the_measured_provider_limit() -> None:
    per_second = (BASE_RPC_BUDGET.feed_calls + BASE_RPC_BUDGET.order_calls) / (
        BASE_RPC_BUDGET.window_s
    )

    assert per_second <= PROVIDER_LIMIT_PER_S * 0.8  # ruang aman >= 20%
    assert BASE_RPC_BUDGET.unit == "JSON-RPC items"
    default_quote = 1 + 2 * 2  # eth_gasPrice + 2 tier x (order + acuan)
    assert 2 * default_quote <= BASE_RPC_BUDGET.order_calls  # fill + potongan exit
    assert 2 * default_quote <= BASE_RPC_BUDGET.feed_calls  # beli + jual sekaligus


def test_jupiter_budget_is_unchanged() -> None:
    assert (JUPITER_BUDGET.window_s, JUPITER_BUDGET.feed_calls, JUPITER_BUDGET.order_calls) == (
        10.0,
        3,
        2,
    )
    assert JUPITER_BUDGET.max_symbols(10) == 1
