"""Data berskrip untuk test backtest: candle 1h buatan tangan dan strategi breakout kecil."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from taos.config.schema import TaosConfig
from taos.domain.types import Candle, MarketRules
from taos.skills.loader import Strategy, parse_strategy

D = Decimal
SYMBOL = "BTC/USDT"
T0 = datetime(2026, 1, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)
RULES = MarketRules(SYMBOL, "BTC", "USDT", D("0.01"), D("0.00001"), D("0.00001"), D(5))
WARMUP = 20  # candle datar sebelum `start`: ATR(14) 1h dan lookback strategi terisi
START = T0 + HOUR * WARMUP

SKILL = """---
name: {name}
description: Breakout 2 candle untuk test backtest.
version: 1.0.0
status: draft
decision_mode: {mode}
signals:
  - type: breakout
    lookback: 2
stop:
  type: pct_stop
  pct: 10
sizing:
  type: fixed_pct
  pct: 1
symbols: [BTC/USDT]
timeframe: 1h
schedule: "0 * * * *"
---
Beli saat menembus high 2 candle, keluar saat jebol low 2 candle.
"""


def strategy(tmp_path: Path, *, mode: str = "script", name: str = "tiny-breakout") -> Strategy:
    path = tmp_path / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = SKILL.format(name=name, mode=mode)
    path.write_text(text, encoding="utf-8")
    return parse_strategy(text, path)


def config(**risk: object) -> TaosConfig:
    return TaosConfig.model_validate(
        {"equity_allocation": "1000", "risk": {"allowlist": {"paper": [SYMBOL]}, **risk}}
    )


def bar(index: int, o: str, h: str, low: str, c: str) -> Candle:
    return Candle("binance", SYMBOL, "1h", T0 + HOUR * index, D(o), D(h), D(low), D(c), D(10))


def flat(count: int, start: int = 0) -> list[Candle]:
    return [bar(start + i, "100", "101", "99", "100") for i in range(count)]


def stop_case() -> list[Candle]:
    """Breakout di candle 20, masuk di open 21 (103), stop 92.70 tersentuh di candle 22."""
    return [
        *flat(WARMUP),
        bar(20, "100", "102.5", "99.5", "102"),
        bar(21, "103", "104", "101", "103.5"),
        bar(22, "103", "103.5", "90", "95"),
        bar(23, "95", "96", "94", "95"),
    ]


def signal_exit_case() -> list[Candle]:
    """Masuk di open 21; candle 22 jebol low 2 candle tanpa menyentuh stop; keluar di open 23."""
    return [
        *flat(WARMUP),
        bar(20, "100", "102.5", "99.5", "102"),
        bar(21, "103", "104", "101", "103.5"),
        bar(22, "103", "103.2", "98", "98.5"),
        bar(23, "99", "99.5", "97", "98"),
    ]
