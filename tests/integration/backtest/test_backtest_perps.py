"""F6-5 (#107): backtest perps — short dibuka di open berikutnya, stop beli di high candle."""

from decimal import Decimal
from pathlib import Path

from taos.backtest.engine import BacktestData, BacktestOptions, run_backtest
from taos.config.schema import TaosConfig
from taos.domain.types import Candle
from taos.skills.loader import parse_strategy
from tests.integration.backtest import scenario as sc

D = Decimal


def _config() -> TaosConfig:
    return TaosConfig.model_validate({
        "equity_allocation": "1000",
        "venues": {"paper": {"type": "paper", "market": "perp"}},
        "risk": {"allowlist": {"paper": [sc.SYMBOL]}},
    })  # fmt: skip


def _run(tmp_path: Path, candles: list[Candle]):  # type: ignore[no-untyped-def]
    text = sc.SKILL.format(name="tiny-short", mode="script").replace(
        "timeframe: 1h", "timeframe: 1h\nsides: short"
    )
    path = tmp_path / "tiny-short" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    options = BacktestOptions(start=sc.START, end=candles[-1].open_time + sc.HOUR,
                              slippage_bps=D(0))  # fmt: skip
    data = BacktestData({(sc.SYMBOL, "1h"): tuple(candles)}, {sc.SYMBOL: sc.RULES})
    return run_backtest(parse_strategy(text, path), _config(), data, options)


def test_short_stop_is_hit_on_the_candle_high(tmp_path: Path) -> None:
    candles = [
        *sc.flat(sc.WARMUP),
        sc.bar(20, "100", "100.5", "97.5", "98"),  # jebol low 2 candle: bearish
        sc.bar(21, "97", "99", "96", "98"),  # short di open 97, stop 106.70
        sc.bar(22, "98", "108", "97", "105"),  # high menyentuh stop
        sc.bar(23, "105", "106", "104", "105"),
    ]

    result = _run(tmp_path, candles)

    [trade] = result.trades
    assert trade.side == "short"
    assert trade.entry_price == D(97)
    assert (trade.exit_reason, trade.exit_price) == ("stop", D("106.70"))
    assert trade.pnl < trade.qty * (D(97) - D("106.70")) < 0  # rugi harga + fee
    assert any("funding" in note for note in result.notes)


def test_bullish_breakout_covers_the_short_at_the_next_open(tmp_path: Path) -> None:
    candles = [
        *sc.flat(sc.WARMUP),
        sc.bar(20, "100", "100.5", "97.5", "98"),
        sc.bar(21, "97", "99", "96", "98"),
        sc.bar(22, "98", "101.5", "97", "101"),  # tembus high 2 candle (99/100.5): bullish
        sc.bar(23, "100", "100.5", "99", "100"),  # cover di open 100
    ]

    result = _run(tmp_path, candles)

    [trade] = result.trades
    assert (trade.side, trade.exit_reason, trade.exit_price) == ("short", "signal", D(100))
    assert trade.pnl < 0


def test_trade_side_is_reported(tmp_path: Path) -> None:
    from taos.backtest.report import render  # noqa: PLC0415

    candles = [
        *sc.flat(sc.WARMUP),
        sc.bar(20, "100", "100.5", "97.5", "98"),
        sc.bar(21, "97", "99", "96", "98"),
        sc.bar(22, "98", "108", "97", "105"),
        sc.bar(23, "105", "106", "104", "105"),
    ]

    result = _run(tmp_path, candles)

    assert result.to_dict()["trades"][0]["side"] == "short"  # type: ignore[index]
    assert any(" short " in line for line in render(result, "USDC"))


def test_missing_atr_history_is_flagged(tmp_path: Path) -> None:
    """#115: Hyperliquid hanya menyimpan ~5000 candle 1h; tanpa ATR, R12/R19 menolak semua."""
    late = [c for c in sc.flat(sc.WARMUP + 10) if c.open_time >= sc.START + sc.HOUR * 3]

    result = _run(tmp_path, late)

    assert any("ATR history" in note for note in result.notes)
