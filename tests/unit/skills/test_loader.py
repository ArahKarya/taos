from decimal import Decimal
from pathlib import Path

import pytest

from taos.skills.loader import StrategyError, load_strategies, parse_strategy, prompt_index
from taos.skills.schema import AtrStop, EmaCross, RiskPerTrade

EXAMPLE = Path(__file__).parents[3] / "src/taos/skills/examples/ema-trend-4h/SKILL.md"

GOOD = """---
name: demo
description: test strategy
version: 1.0.0
status: active
signals:
  - { type: breakout, lookback: 20 }
stop: { type: pct_stop, pct: 2 }
sizing: { type: fixed_pct, pct: 1 }
symbols: [BTC/USDT]
timeframe: 1h
schedule: "0 * * * *"
risk_overrides: { max_order_pct: 1 }
---
Playbook text.
"""


def _write(root: Path, name: str, text: str) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    path = folder / "SKILL.md"
    path.write_text(text, encoding="utf-8")
    return path


def test_example_strategy_matches_spec() -> None:
    strategy = parse_strategy(EXAMPLE.read_text(encoding="utf-8"), EXAMPLE)
    spec = strategy.spec

    assert spec.signals == (EmaCross(type="ema_cross", fast=20, slow=50),)
    assert isinstance(spec.stop, AtrStop)
    assert spec.stop.mult == 2
    assert spec.sizing == RiskPerTrade(type="risk_per_trade", pct="0.5")  # type: ignore[arg-type]
    assert (spec.decision_mode, spec.symbols, spec.timeframe) == ("script", ("BTC/USDT",), "4h")
    assert spec.status == "draft"  # contoh tidak berjalan sampai diaktifkan operator
    assert "Masuk" in strategy.playbook


def test_load_reports_bad_files_without_blocking_others(tmp_path: Path) -> None:
    _write(tmp_path, "demo", GOOD)
    _write(
        tmp_path, "typo", GOOD.replace("name: demo", "name: typo").replace("lookback", "lookbak")
    )
    _write(tmp_path, "nofront", "just text")

    report = load_strategies(tmp_path)

    assert [s.spec.name for s in report.active()] == ["demo"]
    assert sorted(p.parent.name for p, _ in report.errors) == ["nofront", "typo"]
    assert any("lookbak" in msg for _, msg in report.errors)


@pytest.mark.parametrize(
    ("change", "fragment"),
    [
        (("name: demo", "name: other"), "must match its folder"),
        (("timeframe: 1h", "timeframe: 7m"), "timeframe"),
        (("{ type: breakout, lookback: 20 }", "{ type: script, entry: x.py }"), "type"),
        (("status: active", "status: active\nstatus: draft"), "duplicate key"),
        (("pct: 2 }", "pct: 0 }"), "greater than 0"),
        (("version: 1.0.0", "version: one"), "version"),
    ],
)
def test_invalid_frontmatter(tmp_path: Path, change: tuple[str, str], fragment: str) -> None:
    path = _write(tmp_path, "demo", GOOD.replace(*change))

    with pytest.raises(StrategyError, match=fragment):
        parse_strategy(path.read_text(encoding="utf-8"), path)


def test_unclosed_frontmatter(tmp_path: Path) -> None:
    with pytest.raises(StrategyError, match="not closed"):
        parse_strategy("---\nname: demo\n", tmp_path / "demo" / "SKILL.md")


def test_missing_dir_and_prompt_index(tmp_path: Path) -> None:
    assert load_strategies(tmp_path / "none").strategies == ()
    _write(tmp_path, "demo", GOOD)

    index = prompt_index(load_strategies(tmp_path).active())

    assert index == "demo (script, 1h, BTC/USDT)"
    assert prompt_index(()) == "none"


def test_perps_example_parses_with_both_sides_and_leverage() -> None:
    path = EXAMPLE.parents[1] / "ema-trend-perps-4h/SKILL.md"

    strategy = parse_strategy(path.read_text(encoding="utf-8"), path)

    assert strategy.spec.sides == "both"
    assert strategy.spec.leverage == Decimal(2)
    assert list(strategy.spec.symbols) == ["BTC/USDC:USDC"]
    assert strategy.spec.status == "draft"
