"""`taos backtest <skill> --profile --from --to`: cache diisi, hasil teks atau JSON."""

import json
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import duckdb
import pytest
from typer.testing import CliRunner

from taos.backtest import command
from taos.backtest.command import BacktestRequest, backtest_profile
from taos.cli import app
from taos.config.profile import ProfilePaths, init_profile
from taos.domain.types import Candle, MarketRules
from taos.marketdata.cache import MarketCache
from taos.marketdata.source import MarketDataError
from tests.integration.backtest import scenario as sc

D = Decimal
cli = CliRunner()


class ScenarioSource:
    venue = "binance"

    def __init__(self, candles: list[Candle]) -> None:
        # Riwayat datar sebelum T0 menutup seluruh warmup ATR, sehingga cache tidak punya celah.
        self.rows = [*sc.flat(30, start=-30), *candles]
        self.calls = 0
        self.rules_fail = False

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        self.calls += 1
        rows = [replace(c, timeframe=timeframe) for c in self.rows if timeframe == "1h"]
        return [c for c in rows if since is None or c.open_time >= since][:limit]

    def market_rules(self, symbol: str) -> MarketRules:
        if self.rules_fail:
            raise MarketDataError("exchangeInfo unavailable", transient=True)
        return sc.RULES


def _profile() -> ProfilePaths:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    folder = paths.skills / "tiny-breakout"
    folder.mkdir()
    (folder / "SKILL.md").write_text(sc.SKILL.format(name="tiny-breakout", mode="script"))
    return paths


def _request(**kw: object) -> BacktestRequest:
    values: dict[str, object] = {
        "profile": "demo",
        "strategy": "tiny-breakout",
        "start": sc.START,
        "end": sc.T0 + sc.HOUR * 24,
        "slippage_bps": D(0),
    }
    values.update(kw)
    return BacktestRequest(**values)  # type: ignore[arg-type]


def _run(source: ScenarioSource, *, as_json: bool = False, **kw: object) -> tuple[int, str]:
    lines: list[str] = []
    code = backtest_profile(
        _request(**kw), source=source, write=lines.append, as_json=as_json,
        now=lambda: sc.T0 + timedelta(days=30),
    )  # fmt: skip
    return code, "\n".join(lines)


def test_backtest_prints_metrics_and_trades() -> None:
    _profile()

    code, out = _run(ScenarioSource(sc.stop_case()))

    assert code == 0, out
    assert "tiny-breakout" in out
    assert "Trades: 1" in out
    assert "stop" in out
    assert "92.7" in out
    assert "buy & hold" in out


def test_json_output_is_deterministic_and_uses_the_cache() -> None:
    _profile()
    source = ScenarioSource(sc.stop_case())

    code, first = _run(source, as_json=True)
    calls = source.calls
    _, second = _run(source, as_json=True)

    assert code == 0
    assert first == second
    data = json.loads(first)
    assert data["metrics"]["trades"] == 1
    assert data["trades"][0]["exit_reason"] == "stop"
    assert source.calls == calls  # run kedua sepenuhnya dari cache DuckDB


def test_unknown_strategy_is_an_error() -> None:
    _profile()

    code, out = _run(ScenarioSource(sc.stop_case()), strategy="nope")

    assert code == 1
    assert "strategy 'nope' not found" in out


def test_broken_strategy_reports_its_error() -> None:
    paths = _profile()
    (paths.skills / "tiny-breakout" / "SKILL.md").write_text("no frontmatter")

    code, out = _run(ScenarioSource(sc.stop_case()))

    assert code == 1
    assert "frontmatter" in out


def test_timeframe_override_must_be_supported() -> None:
    _profile()

    code, out = _run(ScenarioSource(sc.stop_case()), timeframe="7m")

    assert code == 1
    assert "timeframe" in out


def test_market_data_failure_is_an_error() -> None:
    _profile()
    source = ScenarioSource(sc.stop_case())
    source.rules_fail = True

    code, out = _run(source)

    assert code == 1
    assert "market data" in out


def test_unknown_profile_is_an_error() -> None:
    code, out = _run(ScenarioSource(sc.stop_case()), profile="ghost")

    assert code == 1
    assert "not found" in out


def test_cli_validates_dates() -> None:
    _profile()

    result = cli.invoke(
        app,
        ["backtest", "tiny-breakout", "--profile", "demo", "--from", "2026-02-01", "--to",
         "2026-01-01"],
    )  # fmt: skip

    assert result.exit_code == 1
    assert "--from must be before --to" in result.output


def test_busy_cache_falls_back_to_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    _profile()

    def busy(*_args: object, **_kw: object) -> MarketCache:
        raise duckdb.IOException("Could not set lock on file")

    monkeypatch.setattr(MarketCache, "open", busy)
    code, out = _run(ScenarioSource(sc.stop_case()))

    assert code == 0, out
    assert "history was not saved" in out


def test_cli_runs_backtest(monkeypatch: pytest.MonkeyPatch) -> None:
    _profile()
    monkeypatch.setattr(
        command, "BinancePublicSource", lambda **_kw: ScenarioSource(sc.stop_case())
    )

    result = cli.invoke(
        app,
        ["backtest", "tiny-breakout", "--profile", "demo", "--from", "2026-01-01T20:00",
         "--to", "2026-01-02", "--slippage-bps", "0", "--json"],
    )  # fmt: skip

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["metrics"]["trades"] == 1


def test_cli_rejects_bad_fee() -> None:
    result = cli.invoke(
        app,
        ["backtest", "x", "--profile", "demo", "--from", "2026-01-01", "--to", "2026-01-02",
         "--fee-bps", "abc"],
    )  # fmt: skip

    assert result.exit_code == 1
    assert "--fee-bps must be a number" in result.output


def test_start_in_the_future_has_a_clear_error() -> None:
    _profile()
    lines: list[str] = []

    code = backtest_profile(
        _request(), source=ScenarioSource(sc.stop_case()), write=lines.append,
        now=lambda: sc.START - timedelta(hours=1),
    )  # fmt: skip

    assert code == 1
    assert "in the future" in "\n".join(lines)
