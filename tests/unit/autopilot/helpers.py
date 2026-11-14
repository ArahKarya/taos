"""Bahan test autopilot: strategi SKILL.md dan Facts validator."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from taos.autopilot.overfit_gate import OverfitFacts
from taos.autopilot.validator import Facts, StrategyView
from taos.config.autopilot_schema import AutopilotConfig
from taos.skills.loader import parse_strategy

NOW = datetime(2026, 11, 13, 6, 0, tzinfo=UTC)
# Bukti overfitting yang lolos gerbang: test aktivasi lain tidak perlu mengurusnya.
PASSING_OVERFIT = OverfitFacts(60, Decimal("0.99"), Decimal(10), Decimal(10), Decimal(5), NOW)


def skill(  # noqa: PLR0913 - variasi strategi test
    name: str = "ema-trend",
    *,
    status: str = "draft",
    created_by: str = "operator",
    symbols: str = "[BTC/USDT]",
    stop: str = "{ type: atr_stop, period: 14, mult: 2 }",
    extra: str = "",
    body: str = "# Playbook\n",
    description: str = "test strategy",
) -> str:
    return (
        f"---\nname: {name}\ndescription: {description}\nversion: 1.0.0\nstatus: {status}\n"
        f"created_by: {created_by}\ndecision_mode: script\nsignals:\n"
        "  - { type: ema_cross, fast: 20, slow: 50 }\n"
        f"stop: {stop}\nsizing: {{ type: risk_per_trade, pct: 0.5 }}\nsymbols: {symbols}\n"
        f'timeframe: 4h\nschedule: "5 */4 * * *"\n{extra}---\n{body}'
    )


def view(text: str) -> StrategyView:
    spec = parse_strategy(text, Path(_name(text)) / "SKILL.md").spec
    return StrategyView(spec.name, spec, text, hashlib.sha256(text.encode()).hexdigest())


def _name(text: str) -> str:
    return text.split("name: ", 1)[1].split("\n", 1)[0]


def facts(*texts: str, **changes: object) -> Facts:
    views = {v.name: v for v in (view(t) for t in texts)}
    base = Facts(
        config=AutopilotConfig(enabled=True), mode="paper", real_money=False, venue="paper",
        allowlist=("BTC/USDT", "ETH/USDT"), strategies=views, actions_used=0, backtests_used=0,
        last_change={}, evidence_ok={}, now=NOW, backtest_available=True,
        overfit=dict.fromkeys(views, PASSING_OVERFIT),
    )  # fmt: skip
    return replace(base, **changes)  # pyright: ignore[reportArgumentType]
