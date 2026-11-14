"""Dry-run aktivasi menjelaskan sumber `event`/`regime` (B52) sebelum operator menyetujui."""

from pathlib import Path

from taos.config.schema import TaosConfig
from taos.skills.activation import dry_run, explain
from taos.skills.loader import parse_strategy

TEMPLATE = """---
name: news-ema
description: EMA cross dengan filter berita.
version: 1.0.0
status: draft
signals:
  - {{ type: ema_cross, fast: 5, slow: 9 }}
{extra}
stop: {{ type: pct_stop, pct: "2" }}
sizing: {{ type: fixed_pct, pct: "1" }}
symbols: [BTC/USDT]
timeframe: 4h
schedule: "5 */4 * * *"
---
"""
EVENT = (
    "  - { type: event, sources: [{ channel: rss, url: 'https://feeds.example.org/news.xml' },"
    " { channel: calendar, url: 'https://cal.example.org/m.ics' }] }"
)


def strategy(extra: str = ""):  # type: ignore[no-untyped-def]
    path = Path("/skills/news-ema/SKILL.md")
    return parse_strategy(TEMPLATE.format(extra=extra), path)


def config(**research: object) -> TaosConfig:
    return TaosConfig.model_validate(
        {"risk": {"allowlist": {"paper": ["BTC/USDT"]}}, "research": research}
    )


def test_event_sources_need_enabled_channels_and_allowlisted_hosts() -> None:
    problems = dry_run(strategy(EVENT), config())
    assert any("research.rss" in p and "enabled" in p for p in problems)
    assert any("research.calendar" in p for p in problems)

    partly = config(rss={"enabled": True, "allowed_hosts": ["other.example.org"]},
                    calendar={"enabled": True, "allowed_hosts": ["cal.example.org"]})  # fmt: skip
    problems = dry_run(strategy(EVENT), partly)
    assert problems == ["event source feeds.example.org is not in research.rss.allowed_hosts"]

    ok = config(rss={"enabled": True, "allowed_hosts": ["feeds.example.org"]},
                calendar={"enabled": True, "allowed_hosts": ["cal.example.org"]})  # fmt: skip
    assert dry_run(strategy(EVENT), ok) == []


def test_explain_says_event_is_not_backtested_and_fails_closed() -> None:
    notes = " ".join(explain(strategy(EVENT)))
    assert "not backtested" in notes
    assert "FR-SKL-06" in notes
    assert "LLM key" in notes
    assert "budget" in notes
    assert "size and stop" in notes.lower()


def test_explain_regime_and_plain_strategies() -> None:
    notes = explain(strategy("  - { type: regime, trend_ema: 50 }"))
    assert any("regime" in n and "backtested" in n for n in notes)
    assert explain(strategy()) == []


def test_explain_warns_when_the_lookback_exceeds_one_fetch() -> None:
    notes = " ".join(explain(strategy("  - { type: regime, trend_ema: 400 }")))
    assert "candles" in notes
    assert "1000" in notes
    assert not any("1000" in n for n in explain(strategy("  - { type: regime, trend_ema: 50 }")))


FUNDING = "  - { type: regime, funding_max_pct_hour: '0.01' }"


def test_funding_regime_is_refused_on_a_spot_profile_and_explained() -> None:
    problems = dry_run(strategy(FUNDING), config())
    assert any("funding" in p and "perp" in p for p in problems)

    perp = TaosConfig.model_validate({
        "venues": {"paper": {"type": "paper", "market": "perp"}},
        "risk": {"allowlist": {"paper": ["BTC/USDT"]}},
    })  # fmt: skip
    assert dry_run(strategy(FUNDING), perp) == []
    assert "fail-closed" in " ".join(explain(strategy(FUNDING)))
