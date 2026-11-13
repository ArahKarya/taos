"""`taos backtest` (F2-9): candle diputar lewat Risk Engine, OMS, dan paper venue yang sama."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.backtest.engine import BacktestData, BacktestError, BacktestOptions, run_backtest
from taos.backtest.market import SimClock, SimMarket
from taos.config.schema import TaosConfig
from taos.domain.types import Candle
from taos.skills.runner import CLOSE_MARGIN
from tests.integration.backtest import scenario as sc

D = Decimal
FEE = D("0.001")


def _data(candles: list[Candle]) -> BacktestData:
    return BacktestData({(sc.SYMBOL, "1h"): tuple(candles)}, {sc.SYMBOL: sc.RULES})


def _options(candles: list[Candle], **kw: object) -> BacktestOptions:
    end = candles[-1].open_time + sc.HOUR
    return BacktestOptions(start=sc.START, end=end, **kw)  # type: ignore[arg-type]


def _run(tmp_path: Path, candles: list[Candle], **kw: object):  # type: ignore[no-untyped-def]
    options = _options(candles, slippage_bps=D(0), **kw)
    return run_backtest(sc.strategy(tmp_path), sc.config(), _data(candles), options)


def test_stop_hit_intrabar_matches_hand_calculation(tmp_path: Path) -> None:
    result = _run(tmp_path, sc.stop_case())

    [trade] = result.trades
    # Sinyal dari candle 20 yang sudah tutup; fill di open candle 21, bukan di close candle 20.
    # Keputusan diambil CLOSE_MARGIN setelah candle tutup, seperti di live.
    assert trade.entry_at == sc.T0 + sc.HOUR * 21 + CLOSE_MARGIN
    qty = D("0.09708")  # floor(1000 x 1% / 103, lot 0.00001)
    net = qty * (1 - FEE)  # fee beli dipotong dari BTC
    assert trade.qty == net
    assert trade.exit_reason == "stop"
    assert trade.exit_price == D("92.70")  # stop 10% di bawah 103, di candle 22
    sold = D("0.09698")  # floor qty bersih ke lot; sisanya dust
    proceeds = sold * D("92.70") * (1 - FEE)
    assert trade.pnl == proceeds - sold * (qty * 103 / net)
    dust = net - sold
    assert result.metrics.end_equity == 1000 - qty * 103 + proceeds + dust * D(95)
    assert result.metrics.trades == 1
    assert result.metrics.wins == 0
    # Ekuitas = 1000 + PnL trade + nilai dust (biaya dust tidak masuk PnL trade yang terjual).
    assert any("dust" in note for note in result.notes)


def test_exit_signal_fills_at_next_open(tmp_path: Path) -> None:
    result = _run(tmp_path, sc.signal_exit_case())

    [trade] = result.trades
    assert trade.exit_reason == "signal"
    assert trade.exit_at == sc.T0 + sc.HOUR * 23 + CLOSE_MARGIN
    assert trade.exit_price == D(99)  # open candle 23, bukan close candle 22 (98.5)


def test_gap_below_stop_fills_at_open_not_at_stop(tmp_path: Path) -> None:
    candles = sc.stop_case()
    candles[22] = sc.bar(22, "88", "89", "85", "86")  # dibuka di bawah stop 92.70

    # Breakout candle 21 masih berlaku setelah stop, jadi strategi masuk lagi di open yang sama.
    trade, *_ = _run(tmp_path, candles).trades

    assert trade.exit_reason == "stop"
    assert trade.exit_price == D(88)


def test_stop_checked_on_entry_candle_too(tmp_path: Path) -> None:
    candles = sc.stop_case()
    candles[21] = sc.bar(21, "103", "104", "92", "100")  # candle masuk menyentuh stop

    [trade] = _run(tmp_path, candles).trades

    assert trade.exit_at is not None
    assert trade.exit_at < sc.T0 + sc.HOUR * 22
    assert trade.exit_price == D("92.70")


def test_slippage_and_fee_are_applied(tmp_path: Path) -> None:
    candles = sc.signal_exit_case()
    options = _options(candles, slippage_bps=D(10), fee_bps=D(20))

    [trade] = run_backtest(sc.strategy(tmp_path), sc.config(), _data(candles), options).trades

    assert trade.entry_price > D(103)  # ask = open x (1 + 0.1%), fee 0.2% menaikkan biaya
    assert trade.exit_price == D(99) * (1 - D("0.001"))
    assert trade.pnl < 0  # 103.103 -> 98.901 ditambah fee dua sisi


def test_backtest_is_deterministic(tmp_path: Path) -> None:
    first = _run(tmp_path, sc.stop_case())
    second = _run(tmp_path, sc.stop_case())

    assert first == second
    assert first.to_dict() == second.to_dict()


def test_no_lookahead_future_candles_do_not_change_the_past(tmp_path: Path) -> None:
    base = sc.signal_exit_case()
    future = [
        *base[:22],
        sc.bar(22, "103", "200", "103", "200"),
        sc.bar(23, "200", "201", "199", "200"),
    ]

    past = _run(tmp_path, base)
    altered = _run(tmp_path, future)

    # Keputusan masuk (dari candle <= 20) sama persis; hanya masa depan yang berbeda.
    assert past.trades[0].entry_at == altered.trades[0].entry_at
    assert past.trades[0].entry_price == altered.trades[0].entry_price
    assert past.equity[:3] == altered.equity[:3]


def test_signal_on_last_candle_close_is_not_traded_inside_it(tmp_path: Path) -> None:
    # Breakout di candle terakhir: candle penembusnya sendiri tidak boleh menjadi harga masuk.
    candles = sc.stop_case()[:21]

    result = _run(tmp_path, candles)

    assert result.trades == ()


def test_llm_modes_run_only_their_script_part(tmp_path: Path) -> None:
    candles = sc.stop_case()
    options = _options(candles, slippage_bps=D(0))
    llm = sc.strategy(tmp_path, mode="llm_filter", name="tiny-llm")

    result = run_backtest(llm, sc.config(), _data(candles), options)

    assert len(result.trades) == 1
    assert any("script" in note for note in result.notes)


def test_risk_engine_rejections_are_reported(tmp_path: Path) -> None:
    # R18: stop 10% < 50 x ATR(1h) -> setiap entry ditolak oleh Risk Engine yang sama.
    candles = sc.stop_case()
    options = _options(candles, slippage_bps=D(0))

    result = run_backtest(
        sc.strategy(tmp_path), sc.config(min_stop_atr_mult="50"), _data(candles), options
    )

    assert result.trades == ()
    assert any("R18" in r.reason for r in result.rejections)


def test_open_position_at_end_is_marked_to_market(tmp_path: Path) -> None:
    candles = sc.stop_case()[:22]

    result = _run(tmp_path, candles)

    [trade] = result.trades
    assert trade.exit_reason == "open"
    assert trade.exit_at is None
    assert result.metrics.end_equity != D(1000)


def test_buy_and_hold_baseline(tmp_path: Path) -> None:
    candles = sc.stop_case()

    result = _run(tmp_path, candles)

    # Open candle pertama periode (100) -> close terakhir (95), dikurangi fee beli dan jual.
    assert result.buy_and_hold_pct == (D(95) / D(100) * (1 - FEE) * (1 - FEE) - 1) * 100


def test_equity_curve_has_one_point_per_closed_candle(tmp_path: Path) -> None:
    result = _run(tmp_path, sc.stop_case())

    assert len(result.equity) == 4 + 1  # titik awal + 4 candle dalam periode
    assert result.equity[0].equity == D(1000)
    assert result.equity[0].at == sc.START


def test_sim_market_never_shows_a_candle_before_it_closes() -> None:
    candles = tuple(sc.stop_case())
    clock = SimClock(sc.T0 + sc.HOUR * 21 + CLOSE_MARGIN)
    market = SimMarket(
        {(sc.SYMBOL, "1h"): candles}, {sc.SYMBOL: sc.RULES}, clock, slippage_bps=D(0)
    )

    visible = market.candles(sc.SYMBOL, "1h", 100)
    assert visible[-1].open_time == sc.T0 + sc.HOUR * 20  # candle 21 masih berjalan
    clock.now = sc.T0 + sc.HOUR * 22 - timedelta(microseconds=1)
    assert market.candles(sc.SYMBOL, "1h", 100)[-1].open_time == sc.T0 + sc.HOUR * 20
    clock.now = sc.T0 + sc.HOUR * 22
    assert market.candles(sc.SYMBOL, "1h", 100)[-1].open_time == sc.T0 + sc.HOUR * 21
    assert len(market.candles(sc.SYMBOL, "1h", 3)) == 3


def test_guardian_stop_on_venue_without_native_stops(tmp_path: Path) -> None:
    config = sc.config().model_copy(
        update={
            "venues": {
                "paper": sc.config().venues["paper"].model_copy(update={"exchange": "kraken"})
            }
        }
    )
    candles = sc.stop_case()

    result = run_backtest(
        sc.strategy(tmp_path), config, _data(candles), _options(candles, slippage_bps=D(0))
    )

    [trade] = result.trades
    assert trade.exit_reason == "stop"
    assert trade.exit_price == D("92.70")  # guardian menjual saat bid menyentuh stop


def test_symbol_outside_allowlist_is_flagged(tmp_path: Path) -> None:
    candles = sc.stop_case()
    config = sc.config().model_copy(
        update={"risk": sc.config().risk.model_copy(update={"allowlist": {"paper": ()}})}
    )

    result = run_backtest(
        sc.strategy(tmp_path), config, _data(candles), _options(candles, slippage_bps=D(0))
    )

    assert result.trades == ()
    assert any("allowlist" in note for note in result.notes)
    assert any("R3" in r.reason for r in result.rejections)


def test_kill_switch_trip_is_reported_and_blocks_later_entries(tmp_path: Path) -> None:
    # Rugi harian 0.05%: stop pertama memicu R15. Sejak #85 kill switch aktif di snapshot PnL
    # berikutnya (tanpa menunggu order baru), jadi entry kedua ditolak R1 (kill switch aktif).
    candles = [
        *sc.stop_case()[:23],
        sc.bar(23, "95", "96", "94", "95"),
        sc.bar(24, "95", "96", "94", "95"),
        sc.bar(25, "95", "97.5", "94.5", "97"),  # breakout kedua -> entry di open 26
        sc.bar(26, "97", "98", "96", "97"),
    ]
    config = sc.config(daily_loss_pct="0.05")

    result = run_backtest(
        sc.strategy(tmp_path), config, _data(candles), _options(candles, slippage_bps=D(0))
    )

    assert len(result.trades) == 1
    assert any(r.reason.startswith("R1:") for r in result.rejections)  # kill aktif sebelum order
    assert any("kill switch" in note for note in result.notes)


def test_period_without_candles_is_an_error(tmp_path: Path) -> None:
    candles = sc.stop_case()
    options = BacktestOptions(start=sc.T0 + sc.HOUR * 100, end=sc.T0 + sc.HOUR * 120)

    with pytest.raises(BacktestError, match="no closed candles"):
        run_backtest(sc.strategy(tmp_path), sc.config(), _data(candles), options)


def test_inverted_period_is_an_error(tmp_path: Path) -> None:
    options = BacktestOptions(start=sc.START, end=sc.START)

    with pytest.raises(BacktestError, match="before"):
        run_backtest(sc.strategy(tmp_path), sc.config(), _data(sc.stop_case()), options)


def test_profile_without_paper_venue_is_a_backtest_error(tmp_path: Path) -> None:
    config = sc.config().model_copy(update={"venues": {}})
    candles = sc.stop_case()

    with pytest.raises(BacktestError, match="paper venue"):
        run_backtest(sc.strategy(tmp_path), config, _data(candles), _options(candles))


def test_short_history_is_flagged(tmp_path: Path) -> None:
    candles = sc.stop_case()
    options = BacktestOptions(start=sc.START, end=sc.T0 + sc.HOUR * 40, slippage_bps=D(0))

    result = run_backtest(sc.strategy(tmp_path), sc.config(), _data(candles), options)

    assert any("4 of 20 candles" in note for note in result.notes)


def test_open_trades_do_not_count_in_win_rate(tmp_path: Path) -> None:
    result = _run(tmp_path, sc.stop_case()[:22])

    assert result.metrics.trades == 0
    assert result.metrics.win_rate_pct is None
    assert len(result.trades) == 1


def test_forced_close_by_risk_is_not_labelled_stop(tmp_path: Path) -> None:
    from taos.backtest.trades import exit_reason  # noqa: PLC0415

    assert exit_reason("protective_stop", "guardian") == "stop"
    assert exit_reason("close", "guardian") == "stop"  # stop guardian / penutupan darurat
    assert exit_reason("close", "agent") == "signal"
    assert exit_reason("close", "operator") == "forced"  # kill switch / panic
    del tmp_path


def _live_config(mode: str) -> TaosConfig:
    return TaosConfig.model_validate({
        "mode": mode, "equity_allocation": "1000",
        "venues": {"binance": {"type": "ccxt", "exchange": "binance", "testnet": True},
                   "paper": {"type": "paper", "exchange": "binance"}},
        "risk": {"allowlist": {"binance": [sc.SYMBOL], "paper": [sc.SYMBOL]}},
    })  # fmt: skip


@pytest.mark.parametrize("mode", ["live_micro", "live", "shadow"])
def test_a_live_profile_is_backtested_as_a_simulation(tmp_path: Path, mode: str) -> None:
    """Pi 13 Nov: profil live_micro membuat SEMUA sinyal ditolak R2 ("cannot use a paper
    venue"), jadi backtest selalu 0 trade. Backtest = simulasi: risiko dinilai mode paper."""
    candles = sc.stop_case()
    options = _options(candles, slippage_bps=D(0))

    result = run_backtest(sc.strategy(tmp_path), _live_config(mode), _data(candles), options)

    assert result.rejections == ()
    assert len(result.trades) == 1
    assert any("paper mode" in note for note in result.notes) is (mode != "shadow")
