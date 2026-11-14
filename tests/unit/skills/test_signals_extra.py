"""Sinyal baru: bollinger_reversion, donchian_breakout, macd_cross (event masuk + keadaan keluar,
long dan cermin short). Semua memakai candle tertutup dan gagal tertutup bila data kurang."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.domain.types import Candle
from taos.skills.library import bullish_holds, evaluate_signal, exit_holds
from taos.skills.schema import BollingerReversion, DonchianBreakout, MacdCross

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def bars(closes: list[int], spread: int = 1) -> list[Candle]:
    return [
        Candle("paper", "BTC/USDT", "4h", T0 + timedelta(hours=4 * i), D(c), D(c + spread),
               D(c - spread), D(c), D(1))
        for i, c in enumerate(closes)
    ]  # fmt: skip


BOLL = BollingerReversion(type="bollinger_reversion", period=3, std_mult=D(1))
BOLL_OPP = BollingerReversion(type="bollinger_reversion", period=3, std_mult=D(1), exit="opposite")
DON = DonchianBreakout(type="donchian_breakout", entry_lookback=3, exit_lookback=2)
MACD = MacdCross(type="macd_cross", fast=2, slow=3, signal=2)
MACD_Z = MacdCross(type="macd_cross", fast=2, slow=3, signal=2, zero_filter="with_trend")


# --- bollinger_reversion --------------------------------------------------------------------


def test_bollinger_long_when_close_crosses_below_lower_band() -> None:
    outcome = evaluate_signal(BOLL, bars([10, 10, 10, 10, 5]))

    assert outcome.direction == "long"
    assert "lower band" in outcome.rationale


def test_bollinger_does_not_retrigger_while_staying_below() -> None:
    assert evaluate_signal(BOLL, bars([10, 10, 10, 10, 5, 5])).direction is None


def test_bollinger_bearish_cross_above_upper_band_for_short() -> None:
    assert evaluate_signal(BOLL, bars([10, 10, 10, 10, 15])).direction == "flat"


def test_bollinger_exit_at_middle_or_opposite_band() -> None:
    held_long = bars([10, 10, 10, 10, 5, 10])  # tengah 8,33; atas 10,69

    assert exit_holds(BOLL, held_long) is not None
    assert exit_holds(BOLL_OPP, held_long) is None
    assert exit_holds(BOLL, bars([10, 10, 10, 10, 5, 5])) is None


def test_bollinger_short_exit_mirror() -> None:
    held_short = bars([10, 10, 10, 10, 15, 10])  # tengah 11,67; bawah 8,97 -> sudah di bawah tengah

    assert bullish_holds(BOLL, held_short) is not None
    assert bullish_holds(BOLL_OPP, held_short) is None
    assert bullish_holds(BOLL, bars([10, 10, 10, 10, 15, 15])) is None


def test_bollinger_needs_history() -> None:
    outcome = evaluate_signal(BOLL, bars([10, 10, 10]))

    assert outcome.direction is None
    assert "not enough" in outcome.rationale
    assert exit_holds(BOLL, bars([10, 10])) is None
    assert bullish_holds(BOLL, bars([10, 10])) is None


# --- donchian_breakout ----------------------------------------------------------------------


def test_donchian_entry_on_n_bar_high_and_short_on_n_bar_low() -> None:
    assert evaluate_signal(DON, bars([10, 11, 12, 15])).direction == "long"
    assert evaluate_signal(DON, bars([10, 9, 8, 5])).direction == "flat"
    assert evaluate_signal(DON, bars([10, 11, 12, 12])).direction is None


def test_donchian_exit_uses_the_shorter_exit_channel() -> None:
    held_long = bars([10, 11, 12, 15, 10])  # jebol low 2 candle (11) tetapi bukan low 3 candle (10)

    assert exit_holds(DON, held_long) is not None
    assert (
        evaluate_signal(DON, held_long).direction is None
    )  # exit hanya lewat keadaan, bukan event
    assert exit_holds(DON, bars([10, 11, 12, 15, 12])) is None


def test_donchian_short_exit_mirror() -> None:
    held_short = bars([10, 9, 8, 5, 10])

    assert bullish_holds(DON, held_short) is not None
    assert bullish_holds(DON, bars([10, 9, 8, 5, 8])) is None


def test_donchian_needs_history() -> None:
    assert evaluate_signal(DON, bars([10, 11, 12])).direction is None
    assert "not enough" in evaluate_signal(DON, bars([10, 11, 12])).rationale
    assert exit_holds(DON, bars([10, 11])) is None


# --- macd_cross -----------------------------------------------------------------------------

FLAT_UP = [10] * 7 + [12]
FLAT_DN = [10] * 7 + [8]
NEG_THEN_UP = [20, 18, 16, 14, 12, 10, 10]  # silang naik saat MACD < 0
POS_THEN_DN = [10, 12, 14, 16, 18, 20, 20]  # silang turun saat MACD > 0


def test_macd_cross_up_and_down() -> None:
    assert evaluate_signal(MACD, bars(FLAT_UP)).direction == "long"
    assert evaluate_signal(MACD, bars(FLAT_DN)).direction == "flat"
    assert evaluate_signal(MACD, bars([10] * 8)).direction is None


def test_macd_zero_filter_only_narrows_entries_with_trend() -> None:
    assert evaluate_signal(MACD, bars(NEG_THEN_UP)).direction == "long"
    assert evaluate_signal(MACD_Z, bars(NEG_THEN_UP)).direction is None  # MACD < 0: long ditahan
    assert evaluate_signal(MACD, bars(POS_THEN_DN)).direction == "flat"
    assert evaluate_signal(MACD_Z, bars(POS_THEN_DN)).direction is None  # MACD > 0: short ditahan
    assert evaluate_signal(MACD_Z, bars(FLAT_UP)).direction == "long"
    assert evaluate_signal(MACD_Z, bars(FLAT_DN)).direction == "flat"


def test_macd_exit_state_ignores_zero_filter() -> None:
    assert exit_holds(MACD_Z, bars(POS_THEN_DN)) is not None  # MACD di bawah sinyal
    assert exit_holds(MACD_Z, bars(FLAT_UP)) is None
    assert bullish_holds(MACD_Z, bars(NEG_THEN_UP)) is not None
    assert bullish_holds(MACD_Z, bars(FLAT_DN)) is None


def test_macd_needs_history() -> None:
    outcome = evaluate_signal(MACD, bars([10, 11, 12]))

    assert outcome.direction is None
    assert "not enough" in outcome.rationale
    assert exit_holds(MACD, bars([10, 11, 12])) is None


@pytest.mark.parametrize("spec", [BOLL, DON, MACD])
def test_new_signals_are_triggers_not_filters(spec: object) -> None:
    from taos.skills.schema import is_filter  # noqa: PLC0415

    assert not is_filter(spec)  # type: ignore[arg-type]
