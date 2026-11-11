"""F7-1: backtest venue DEX — candle acuan, fee/slippage konstan, stop dijaga guardian, catatan
bahwa price impact Jupiter historis tidak tersedia."""

from decimal import Decimal
from pathlib import Path

from taos.backtest.engine import BacktestData, BacktestOptions, run_backtest
from taos.config.schema import TaosConfig
from taos.skills.loader import parse_strategy
from tests.integration.backtest import scenario as sc

D = Decimal
SOL = {"mint": "So11111111111111111111111111111111111111112", "decimals": 9,
       "reference": "SOL/USDT"}  # fmt: skip


def _config() -> TaosConfig:
    # Skema saja (tanpa validate_combinations): skenario backtest memakai simbol BTC/USDT bersama.
    return TaosConfig.model_validate({
        "equity_allocation": "1000",
        "venues": {"paper": {"type": "paper", "chain": "solana", "tokens": {"SOL": SOL}}},
        "risk": {"allowlist": {"paper": [sc.SYMBOL]}},
    })  # fmt: skip


def test_dex_backtest_uses_guardian_stop_and_notes_missing_price_impact(tmp_path: Path) -> None:
    candles = sc.stop_case()
    options = BacktestOptions(start=sc.START, end=candles[-1].open_time + sc.HOUR,
                              fee_bps=D(30), slippage_bps=D(0))  # fmt: skip
    data = BacktestData({(sc.SYMBOL, "1h"): tuple(candles)}, {sc.SYMBOL: sc.RULES})

    result = run_backtest(sc.strategy(tmp_path), _config(), data, options)

    [trade] = result.trades
    assert trade.exit_reason == "stop"
    assert trade.exit_price == D("92.70")  # guardian menutup di harga stop (tanpa stop native)
    notes = " ".join(result.notes)
    assert "price impact" in notes
    assert "30 bps" in notes


def test_dex_backtest_has_no_native_stop_so_r8_caps_entries(tmp_path: Path) -> None:
    # Tanpa stop native, R8 membatasi order ke 1% ekuitas: entri 2% ditolak (venue CEX: diterima).
    strategy = sc.strategy(tmp_path)
    text = strategy.path.read_text(encoding="utf-8").replace("  pct: 1\n", "  pct: 2\n")
    strategy.path.write_text(text, encoding="utf-8")
    candles = sc.stop_case()
    options = BacktestOptions(start=sc.START, end=candles[-1].open_time + sc.HOUR,
                              slippage_bps=D(0))  # fmt: skip
    data = BacktestData({(sc.SYMBOL, "1h"): tuple(candles)}, {sc.SYMBOL: sc.RULES})

    result = run_backtest(parse_strategy(text, strategy.path), _config(), data, options)

    assert result.trades == ()
    assert any(r.reason.startswith("R8") for r in result.rejections)


def test_evm_dex_backtest_notes_missing_uniswap_impact_and_gas(tmp_path: Path) -> None:
    # F7-4: venue `chain: base` memakai jalur backtest DEX yang sama (guardian, fee konstan).
    weth = {"address": "0x4200000000000000000000000000000000000006", "decimals": 18,
            "reference": "ETH/USDT"}  # fmt: skip
    config = TaosConfig.model_validate({
        "equity_allocation": "1000",
        "venues": {"paper": {"type": "paper", "chain": "base", "tokens": {"WETH": weth}}},
        "risk": {"allowlist": {"paper": [sc.SYMBOL]}},
    })  # fmt: skip
    candles = sc.stop_case()
    options = BacktestOptions(start=sc.START, end=candles[-1].open_time + sc.HOUR,
                              fee_bps=D(30), slippage_bps=D(0))  # fmt: skip
    data = BacktestData({(sc.SYMBOL, "1h"): tuple(candles)}, {sc.SYMBOL: sc.RULES})

    result = run_backtest(sc.strategy(tmp_path), config, data, options)

    [trade] = result.trades
    assert trade.exit_reason == "stop"
    assert trade.exit_price == D("92.70")  # guardian, tanpa stop native
    notes = " ".join(result.notes)
    assert "Uniswap v3" in notes
    assert "gas" in notes
