"""Sizing `vol_target`: ukuran dari volatilitas per candle, dipotong `max_pct`; hanya mengusulkan,
Risk Engine dan plafon runner tetap memotong di atasnya."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.domain.types import Candle
from taos.skills.library import position_size
from taos.skills.schema import FixedPct, RiskPerTrade, VolTarget

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def bars(closes: list[int], spread: int = 1) -> list[Candle]:
    return [
        Candle("paper", "BTC/USDT", "4h", T0 + timedelta(hours=4 * i), D(c), D(c + spread),
               D(c - spread), D(c), D(1))
        for i, c in enumerate(closes)
    ]  # fmt: skip


def vol(**kw: object) -> VolTarget:
    return VolTarget.model_validate(
        {"type": "vol_target", "target_pct": "0.5", "max_pct": "50", **kw}
    )


def size(spec: VolTarget, candles: list[Candle], entry: str = "100") -> Decimal:
    return position_size(
        spec, equity=D(1000), entry=D(entry), stop=D(95), side="long", candles=candles
    )


def test_atr_target_scales_notional_inversely_to_volatility() -> None:
    # ATR konstan 2 = 2% dari harga 100; target 0,5% -> notional 25% ekuitas = 250 -> qty 2,5
    assert size(vol(period=3), bars([100] * 6)) == D("2.5")
    # volatilitas dua kali lipat (ATR 4) -> ukuran separuhnya
    assert size(vol(period=3), bars([100] * 6, spread=2)) == D("1.25")


def test_max_pct_caps_the_notional() -> None:
    assert size(vol(period=3, max_pct="10"), bars([100] * 6)) == D(1)  # 10% x 1000 / 100


def test_stdev_method_uses_return_volatility() -> None:
    closes = [100, 110, 99, 108, 97]  # return bergantian +-10% -> stdev populasi mendekati 10%
    spec = vol(method="stdev", period=2, target_pct="1", max_pct="100")
    qty = size(spec, bars(closes), entry="100")

    assert D("0.9") < qty < D("1.1")  # notional ~10% ekuitas = 100 -> qty ~ 1


def test_insufficient_or_zero_volatility_fails_closed() -> None:
    with pytest.raises(ValueError, match="not enough candles"):
        size(vol(period=14), bars([100] * 5))
    with pytest.raises(ValueError, match="zero volatility"):
        size(vol(method="stdev", period=3), bars([100] * 8))
    with pytest.raises(ValueError, match="candles"):
        position_size(vol(), equity=D(1000), entry=D(100), stop=D(95), side="long")


def test_other_sizing_modes_are_unchanged() -> None:
    kw = {"equity": D(1000), "entry": D(100), "stop": D(95), "side": "long"}

    assert position_size(FixedPct(type="fixed_pct", pct=D(10)), **kw) == D(1)  # type: ignore[arg-type]
    assert position_size(RiskPerTrade(type="risk_per_trade", pct=D(1)), **kw) == D(2)  # type: ignore[arg-type]
