"""`taos report` (F2-10): metrik dari journal dicocokkan dengan kasus kecil yang dihitung manual."""

import json
import sqlite3
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos.backtest.engine import run_backtest
from taos.backtest.results import BacktestData, BacktestOptions
from taos.cli import app
from taos.config.loader import load_config
from taos.domain.types import Candle, OrderIntent
from taos.oms.costs import LlmCostLedger
from taos.report import ReportRequest, build_report, report_profile
from taos.runtime import build_paper_runtime
from tests.integration.backtest import scenario as sc
from tests.integration.backtest.test_command import ScenarioSource
from tests.integration.test_operator import SYMBOL, FakeSource, _profile

D = Decimal
FEE = D("0.001")
NET = D("0.1") * (1 - FEE)  # 0.0999 BTC setelah fee beli; kelipatan lot, jadi tanpa dust
COST = D("0.1") * D("100.01")
PNL_STOP = NET * 96 * (1 - FEE) - COST  # stop terisi di bid 96
PNL_PROFIT = NET * 110 * (1 - FEE) - COST  # ditutup operator di bid 110
cli = CliRunner()
# avg_entry = biaya / qty bersih dibulatkan di presisi Decimal (28 digit): toleransi 1e-20.
TOL = D("1e-20")


def close(actual: Decimal | None, expected: Decimal) -> bool:
    return actual is not None and abs(actual - expected) < TOL


def _intent(**kw: object) -> OrderIntent:
    return OrderIntent(
        venue="paper", symbol=SYMBOL, side="buy", type="market", qty=D("0.1"),
        attached_stop_loss=D(97), **kw,  # type: ignore[arg-type]
    )  # fmt: skip


def _price(runtime: object, source: FakeSource, bid: str, ask: str) -> None:
    source.bid, source.ask = D(bid), D(ask)
    runtime.feed.poll_once()  # type: ignore[attr-defined]
    runtime.venue.process_market()  # type: ignore[attr-defined]
    runtime.oms.sync()  # type: ignore[attr-defined]


def _journal() -> str:
    """Satu trade strategi kena stop, satu trade operator untung, biaya LLM, tiga snapshot."""
    _profile()
    source = FakeSource()
    runtime = build_paper_runtime("demo", source=source, with_cache=False)
    try:
        oms = runtime.oms
        runtime.pnl.tick()
        sid = oms.journal.ensure_strategy("ema-trend-4h", "1.0.0", created_by="operator")
        assert oms.submit(_intent(strategy_id=sid)).accepted
        _price(runtime, source, "96", "96.02")
        oms.record_pnl()
        _price(runtime, source, "99.99", "100.01")
        assert oms.submit(_intent()).accepted
        _price(runtime, source, "110", "110.02")
        closed = oms.close_position("paper", SYMBOL, origin="operator", reason="take profit")
        assert closed is not None
        assert closed.accepted
        oms.record_pnl()
        ledger = LlmCostLedger.for_oms(oms)
        for strategy_id, cost, priced in (
            (sid, "0.30", True),
            (None, "0.20", True),
            (None, "0", False),
        ):
            ledger.record(session_id="s", model="m", task="agent", input_tokens=1,
                          output_tokens=1, cost_usd=D(cost), priced=priced,
                          strategy_id=strategy_id)  # fmt: skip
        return sid
    finally:
        runtime.close()


def _report(**kw: object):  # type: ignore[no-untyped-def]
    return build_report(
        ReportRequest("demo", baselines=False, **kw),  # type: ignore[arg-type]
        source=None, now=datetime.now().astimezone(),
    )  # fmt: skip


def test_profile_report_matches_hand_calculation() -> None:
    _journal()

    report = _report()
    m = report.metrics

    assert m.trades == 2
    assert m.wins == 1
    assert m.win_rate_pct == D(50)
    assert close(m.expectancy, (PNL_STOP + PNL_PROFIT) / 2)
    assert m.start_equity == D(1000)
    assert close(m.end_equity, D(1000) + PNL_STOP + PNL_PROFIT)
    assert m.llm_cost == D("0.50")
    assert m.llm_cost_per_trade == D("0.25")
    assert close(m.net_return_pct, (PNL_STOP + PNL_PROFIT - D("0.50")) / 1000 * 100)
    # Puncak 1000 -> lembah 1000 + PNL_STOP.
    assert close(m.max_drawdown_pct, -PNL_STOP / 1000 * 100)
    fees = 2 * D("0.0001") * D("100.01") + NET * (96 + 110) * FEE
    assert close(m.fees, fees)
    assert report.unpriced_llm_calls == 1
    assert [(c.strategy, c.trades) for c in report.by_strategy] == [
        ("ema-trend-4h", 1),
        (None, 1),
    ]
    assert report.by_strategy[0].llm_cost == D("0.30")
    assert close(report.by_strategy[1].pnl, PNL_PROFIT)


def test_strategy_report_allocates_only_its_trades_and_costs() -> None:
    _journal()

    m = _report(strategy="ema-trend-4h").metrics

    assert m.trades == 1
    assert close(m.expectancy, PNL_STOP)
    assert m.llm_cost == D("0.30")
    assert m.llm_cost_per_trade == D("0.30")
    assert close(m.end_equity, D(1000) + PNL_STOP)
    assert close(m.net_return_pct, (PNL_STOP - D("0.30")) / 1000 * 100)


def test_report_prints_and_emits_json() -> None:
    _journal()
    lines: list[str] = []

    code = report_profile(ReportRequest("demo", baselines=False), write=lines.append)
    assert code == 0
    text = "\n".join(lines)
    assert "Trades: 2 closed, 0 open" in text
    assert "ema-trend-4h: 1 trades" in text
    assert "LLM calls without pricing: 1" in text

    result = cli.invoke(app, ["report", "--profile", "demo", "--no-baselines", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["metrics"]["trades"] == 2


def test_report_without_activity_is_a_clear_error() -> None:
    _profile()
    lines: list[str] = []

    assert report_profile(ReportRequest("demo"), write=lines.append) == 1
    assert "no trading" in lines[0]


def test_unknown_profile_is_an_error() -> None:
    lines: list[str] = []

    assert report_profile(ReportRequest("ghost"), write=lines.append) == 1
    assert "not found" in lines[0]


def test_script_baseline_is_the_backtest_of_the_same_period() -> None:
    _journal()
    _skill_profile_add()
    source = ScenarioSource(sc.stop_case())
    until = sc.T0 + sc.HOUR * 24

    report = build_report(
        ReportRequest("demo", strategy="tiny-breakout", since=sc.START), source=source, now=until
    )

    strategy = next(iter(_strategies()))
    candles = tuple(replace(c) for c in source.rows)
    expected = run_backtest(
        strategy,
        load_config(_paths().config),
        BacktestData({(sc.SYMBOL, "1h"): candles}, {sc.SYMBOL: sc.RULES}),
        BacktestOptions(start=sc.START, end=until),
    )
    assert report.script_return_pct == expected.metrics.net_return_pct
    assert report.buy_and_hold_pct == expected.buy_and_hold_pct


def test_buy_and_hold_baseline_without_strategy() -> None:
    _journal()
    rows: list[Candle] = [sc.bar(i, "100", "101", "99", "100") for i in range(23)]
    rows.append(sc.bar(23, "100", "111", "99", "110"))

    report = build_report(
        ReportRequest("demo", since=sc.T0), source=ScenarioSource(rows), now=sc.T0 + sc.HOUR * 24
    )

    assert report.buy_and_hold_pct == (D("1.1") * (1 - FEE) ** 2 - 1) * 100


def test_baseline_failure_keeps_the_report() -> None:
    _journal()
    source = ScenarioSource([])
    source.rules_fail = True
    _skill_profile_add()

    report = build_report(
        ReportRequest("demo", strategy="tiny-breakout", since=sc.START),
        source=source, now=sc.T0 + sc.HOUR * 24,
    )  # fmt: skip

    assert report.script_return_pct is None
    assert any("baselines unavailable" in n for n in report.notes)


def _paths():  # type: ignore[no-untyped-def]
    from taos.config.profile import profile_paths  # noqa: PLC0415

    return profile_paths("demo")


def _skill_profile_add() -> None:
    folder = _paths().skills / "tiny-breakout"
    folder.mkdir(exist_ok=True)
    (folder / "SKILL.md").write_text(sc.SKILL.format(name="tiny-breakout", mode="llm_filter"))


def _strategies():  # type: ignore[no-untyped-def]
    from taos.skills.loader import load_strategies  # noqa: PLC0415

    return [
        s for s in load_strategies(_paths().skills).strategies if s.spec.name == "tiny-breakout"
    ]


def test_journal_without_migration_0004_is_a_clear_error() -> None:
    _journal()
    conn = sqlite3.connect(_paths().trades_db)
    conn.execute("DROP TABLE trades")  # journal versi lama: belum ada ledger trade
    conn.close()
    lines: list[str] = []

    assert report_profile(ReportRequest("demo", baselines=False), write=lines.append) == 1
    assert "taos run" in lines[0]


def test_profile_path_with_uri_characters(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "a b?c#d%41"
    home.mkdir()
    monkeypatch.setenv("TAOS_HOME", str(home))
    _journal()

    assert _report().metrics.trades == 2


def test_missing_strategy_files_are_noted() -> None:
    _journal()
    rows = [sc.bar(i, "100", "101", "99", "100") for i in range(24)]

    report = build_report(
        ReportRequest("demo", strategy="retired-strategy", since=sc.T0),
        source=ScenarioSource(rows), now=sc.T0 + sc.HOUR * 24,
    )  # fmt: skip

    assert report.script_return_pct is None
    assert report.buy_and_hold_pct is not None
    assert any("not found" in n for n in report.notes)
