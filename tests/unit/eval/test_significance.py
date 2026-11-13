"""Q1 §1: uji edge vs entry acak (Monte Carlo), episode, dan koreksi jumlah percobaan."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.eval.significance import (
    MAX_DRAWS,
    MIN_EPISODES,
    PriceSeries,
    SigTrade,
    _pools,  # pyright: ignore[reportPrivateUsage]
    count_episodes,
    default_seed,
    sidak,
    significance,
)

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=UTC)
H = timedelta(hours=1)


def _series(closes: list[Decimal]) -> PriceSeries:
    return PriceSeries(tuple(T0 + H * i for i in range(len(closes))), tuple(closes))


def _zigzag(n: int) -> list[Decimal]:
    """Naik 1 % tiap candle genap, turun 1 % tiap candle ganjil: tanpa tren."""
    out = [D(100)]
    for i in range(1, n):
        out.append(out[-1] * (D("1.01") if i % 2 else D("0.99")))
    return out


def _trade(i: int, prices: PriceSeries, *, side: str = "long", hold: int = 1,
           cost: Decimal = Decimal(0)) -> SigTrade:  # fmt: skip
    c = prices.close
    raw = c[i + hold] / c[i] - 1
    raw = raw if side == "long" else -raw
    return SigTrade("BTC/USDT", side, prices.opened_at[i], prices.opened_at[i + hold],  # type: ignore[arg-type]
                    raw - cost, cost)  # fmt: skip


def test_perfect_timing_is_strong() -> None:
    prices = _series(_zigzag(400))
    # Selalu masuk tepat sebelum candle naik, dengan jeda cukup agar tiap trade episode sendiri.
    trades = [_trade(i, prices) for i in range(0, 380, 4)]

    sig = significance(trades, {"BTC/USDT": prices}, runs=500, seed=7)

    assert sig.episodes == len(trades) >= MIN_EPISODES
    assert sig.status == "strong"
    assert sig.p_value is not None
    assert sig.p_value < D("0.01")
    assert sig.observed_pct > sig.random_p95_pct


def test_random_timing_is_random_like_and_deterministic() -> None:
    prices = _series(_zigzag(400))
    trades = [_trade(i, prices) for i in range(1, 380, 8)] + [
        _trade(i, prices) for i in range(4, 380, 8)
    ]  # separuh salah arah, separuh benar

    a = significance(trades, {"BTC/USDT": prices}, runs=300, seed=3)
    b = significance(trades, {"BTC/USDT": prices}, runs=300, seed=3)

    assert a == b
    assert a.status == "random_like"
    assert a.p_value is not None
    assert a.p_value > D("0.05")


def test_drift_is_not_skill() -> None:
    """Pasar naik terus: long acak juga untung, jadi long yang untung bukan bukti edge."""
    closes = [D(100) * D("1.002") ** i for i in range(300)]
    prices = _series(closes)
    trades = [_trade(i, prices, hold=3) for i in range(0, 280, 10)]

    sig = significance(trades, {"BTC/USDT": prices}, runs=300, seed=1)

    assert sig.observed_pct > 0
    assert sig.status == "random_like"


def test_cost_is_charged_to_random_trades_too() -> None:
    prices = _series([D(100)] * 100)  # harga datar
    trades = [_trade(i, prices, cost=D("0.003")) for i in range(0, 90, 3)]

    sig = significance(trades, {"BTC/USDT": prices}, runs=200, seed=1)

    assert sig.random_median_pct == sig.observed_pct == D("-9.00")  # 30 x -0,3 %
    assert sig.p_value == D(1)


def test_insufficient_episodes_and_excluded_trades() -> None:
    prices = _series(_zigzag(50))
    trades = [_trade(i, prices) for i in range(0, 40, 4)]
    ghost = SigTrade("ETH/USDT", "long", T0, T0 + H, D("0.01"), D(0))

    sig = significance([*trades, ghost], {"BTC/USDT": prices}, runs=100, seed=1)

    assert sig.status == "insufficient"
    assert (sig.trades, sig.excluded) == (10, 1)
    assert any("excluded" in n for n in sig.notes)
    assert any("not evidence" in n for n in sig.notes)


def test_clustered_same_direction_trades_are_one_episode() -> None:
    prices = _series(_zigzag(100))
    a = _trade(0, prices, hold=2)
    b = _trade(3, prices, hold=2)  # mulai 1 candle setelah a keluar (<= lama a): episode sama
    c = _trade(20, prices, hold=2)
    d = _trade(23, prices, side="short", hold=2)  # arah beda: episode baru

    assert count_episodes([a, b, c, d]) == 3


def test_trials_adjust_p_and_status() -> None:
    prices = _series(_zigzag(400))
    trades = [_trade(i, prices) for i in range(0, 380, 4)]

    one = significance(trades, {"BTC/USDT": prices}, runs=200, seed=2)
    many = significance(trades, {"BTC/USDT": prices}, runs=200, seed=2, trials=1000)

    assert one.p_value == many.p_value
    assert many.p_adjusted is not None
    assert one.p_adjusted is not None
    assert many.p_adjusted > one.p_adjusted
    assert many.status == "random_like"  # 1 - (1 - 1/201)^1000 ~ 0.99
    assert any("1000 configurations" in n for n in many.notes)


def test_sidak_and_seed() -> None:
    assert sidak(D("0.05"), 1) == D("0.05")
    assert sidak(D("0.01"), 10) == D(1) - D("0.99") ** 10
    assert default_seed("s", "1", "a", "b", 3) == default_seed("s", "1", "a", "b", 3)
    assert default_seed("s", "1", "a", "b", 3) != default_seed("s", "2", "a", "b", 3)


@pytest.mark.parametrize("runs", [99, 10_001])
def test_runs_bounds(runs: int) -> None:
    with pytest.raises(ValueError, match="runs"):
        significance([], {}, runs=runs, seed=1)


def test_empty_input() -> None:
    sig = significance([], {}, runs=100, seed=1)
    assert sig.status == "insufficient"
    assert sig.p_value is None
    assert sig.p_adjusted is None
    assert sig.trades == 0


def test_to_dict_uses_strings() -> None:
    prices = _series(_zigzag(400))
    trades = [_trade(i, prices) for i in range(0, 380, 4)]
    data = significance(trades, {"BTC/USDT": prices}, runs=100, seed=9).to_dict()

    assert data["status"] == "strong"
    assert isinstance(data["p_value"], str)
    assert isinstance(data["observed_pct"], str)
    assert data["seed"] == "9"
    assert data["runs"] == 100


def test_seed_is_a_decimal_string_without_precision_loss() -> None:
    """Review M6: seed 64-bit melebihi 2^53; sebagai angka JSON, JavaScript membulatkannya."""
    big = 2**64 - 1
    data = significance([], {}, runs=100, seed=big).to_dict()

    assert data["seed"] == "18446744073709551615"


def test_short_drift_in_falling_market_is_not_skill() -> None:
    closes = [D(100) * D("0.998") ** i for i in range(300)]
    prices = _series(closes)
    trades = [_trade(i, prices, side="short", hold=3) for i in range(0, 280, 10)]

    sig = significance(trades, {"BTC/USDT": prices}, runs=300, seed=1)

    assert sig.observed_pct > 0
    assert sig.status == "random_like"


def test_work_is_capped_by_reducing_runs() -> None:
    """Review H1: pekerjaan (runs x trades) dibatasi agar daemon di Pi tidak tercekik."""
    prices = _series(_zigzag(400))
    one = _trade(0, prices)
    trades = [one] * (MAX_DRAWS // 500)  # 500 runs muat; 1000 tidak

    sig = significance(trades, {"BTC/USDT": prices}, runs=1000, seed=1)

    assert sig.runs == 500
    assert any("runs reduced" in n for n in sig.notes)


def test_pools_are_shared_not_copied_per_trade() -> None:
    """Review H1: memori O(candle), bukan O(trade x candle)."""
    prices = _series(_zigzag(400))
    trades = [_trade(i, prices, cost=D("0.001") * (i % 3)) for i in range(0, 380, 4)]

    pools, costs, used = _pools(trades, {"BTC/USDT": prices})

    assert len(used) == len(trades)
    assert len({id(p) for p in pools}) == 1  # satu tuple bersama untuk (simbol, arah, tahan)
    assert sum(costs, D(0)) == sum((t.cost for t in trades), D(0))


def test_trades_outside_the_price_series_are_excluded() -> None:
    """Review M2: cache lebih pendek dari periode tidak boleh memalsukan lama tahan."""
    prices = _series(_zigzag(100))
    inside = _trade(10, prices, hold=3)
    before = SigTrade("BTC/USDT", "long", T0 - 5 * H, T0 + 2 * H, D("0.01"), D(0))
    after = SigTrade("BTC/USDT", "long", T0 + 98 * H, T0 + 140 * H, D("0.01"), D(0))

    sig = significance([inside, before, after], {"BTC/USDT": prices}, runs=100, seed=1)

    assert (sig.trades, sig.excluded) == (1, 2)


def test_pool_memory_is_bounded_across_many_hold_lengths() -> None:
    """Review H1 (sisa): banyak lama tahan berbeda tidak boleh menumpuk pool di memori Pi.
    Di atas anggaran, pool dihitung saat ditarik; hasilnya identik dengan pool tersimpan."""
    prices = _series(_zigzag(400))
    trades = [_trade(i, prices, side="short" if i % 2 else "long", hold=1 + i % 60)
              for i in range(0, 300, 5)]  # fmt: skip

    stored = significance(trades, {"BTC/USDT": prices}, runs=200, seed=4)
    pools, _costs, _used = _pools(trades, {"BTC/USDT": prices}, budget=1000)
    lazy = significance(trades, {"BTC/USDT": prices}, runs=200, seed=4, pool_budget=1000)

    distinct = {id(p): p for p in pools if isinstance(p, tuple)}
    assert sum(len(p) for p in distinct.values()) <= 1000
    assert any(not isinstance(p, tuple) for p in pools)
    assert lazy == stored
