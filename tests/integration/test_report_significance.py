"""`taos report` + signifikansi live (Q1 §3.1, B64): satu baris per strategi dan blok JSON."""

import json
from datetime import timedelta
from typing import NoReturn

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.config.profile import ProfilePaths
from taos.eval import live_significance as ls
from taos.report import ReportRequest, build_report, render_report, report_to_dict
from tests.integration.sigseed import (
    NOW,
    alternating,
    make_sig_profile,
    seed_candles,
    seed_trades,
    spaced,
    start_for,
)

cli = CliRunner()


@pytest.fixture
def paths() -> ProfilePaths:
    found = make_sig_profile()
    closes = alternating(102)
    seed_candles(found, closes, start=start_for(102))
    seed_trades(found, closes, spaced(25), start=start_for(102))
    return found


def _report(strategy: str | None = "momentum"):  # type: ignore[no-untyped-def]
    return build_report(
        ReportRequest("demo", strategy=strategy, baselines=False), source=None, now=NOW
    )


def test_strategy_report_carries_both_windows(paths: ProfilePaths) -> None:
    report = _report()

    ((name, live),) = report.significance
    assert name == "momentum"
    assert live is not None
    assert live.all is not None
    assert live.all.status == "strong"
    assert live.recent is not None


def test_text_has_one_edge_line_per_window(paths: ProfilePaths) -> None:
    lines = render_report(_report())

    edge = [line for line in lines if line.startswith("Edge vs random")]
    assert len(edge) == 2
    assert edge[0].startswith("Edge vs random · momentum · all (180 days): p=0.00")
    assert edge[0].endswith("→ strong · 25 trades / 25 episodes")
    assert edge[1].startswith("Edge vs random · momentum · recent (last 30 trades): p=")


def test_profile_report_lists_every_named_strategy(paths: ProfilePaths) -> None:
    report = _report(strategy=None)

    assert [name for name, _live in report.significance] == ["momentum"]


def test_json_has_significance_by_strategy(paths: ProfilePaths) -> None:
    body = report_to_dict(_report())

    block = body["significance"]
    assert isinstance(block, dict)
    momentum = block["momentum"]  # pyright: ignore[reportUnknownVariableType]
    assert set(momentum) == {"all", "recent", "trials", "computed_at"}  # pyright: ignore[reportUnknownArgumentType]
    assert momentum["all"]["status"] == "strong"  # pyright: ignore[reportIndexIssue]
    assert momentum["computed_at"] == "2026-11-11T05:00:00Z"


def test_insufficient_is_rendered_as_not_enough_data() -> None:
    found = make_sig_profile()
    closes = alternating(30)
    seed_candles(found, closes, start=start_for(30))
    seed_trades(found, closes, spaced(5), start=start_for(30))

    edge = [line for line in render_report(_report()) if line.startswith("Edge vs random")]

    assert edge[0].endswith("all (180 days): insufficient: not enough data · 5 trades / 5 episodes")
    assert "p=" not in edge[0]


def test_strategy_without_closed_trades_says_so() -> None:
    found = make_sig_profile()
    seed_trades(found, alternating(4), [], start=start_for(4))

    request = ReportRequest("demo", strategy="momentum", since=NOW - timedelta(days=7),
                            baselines=False)  # fmt: skip
    lines = render_report(build_report(request, source=None, now=NOW))

    assert "Edge vs random · momentum: no closed trades yet" in lines


def test_cli_json_includes_significance(paths: ProfilePaths) -> None:
    result = cli.invoke(app, ["report", "--profile", "demo", "--strategy", "momentum",
                              "--no-baselines", "--json"])  # fmt: skip

    assert result.exit_code == 0, result.output
    body = json.loads(result.output)
    assert body["significance"]["momentum"]["all"]["trades"] == 25


def test_unexpected_significance_error_never_breaks_the_report(
    paths: ProfilePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review M5: bug Q1 (mis. KeyError) hanya menjadi catatan; laporan tetap jadi."""

    def broken(*_a: object, **_kw: object) -> NoReturn:
        raise KeyError("boom")

    monkeypatch.setattr(ls, "evaluate", broken)

    report = _report()

    assert report.significance == (("momentum", None),)
    assert any("edge vs random for momentum unavailable: KeyError" in n for n in report.notes)
    assert report.metrics.trades == 25
