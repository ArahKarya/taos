"""`taos backtest sweep|walkforward`: profil, cache bersama, teks, `--json`, `--csv`, CLI."""

import csv
import json
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos.backtest import command
from taos.backtest.command import BacktestRequest
from taos.backtest.harness import WalkForwardPlan
from taos.backtest.harness_command import (
    HarnessRequest,
    parse_span,
    sweep_profile,
    walkforward_profile,
)
from taos.cli import app
from taos.config.profile import init_profile
from taos.domain.types import Candle, MarketRules
from tests.integration.backtest import scenario as sc
from tests.integration.backtest import walk

D = Decimal
H = sc.HOUR
cli = CliRunner()
PLAN = [("win", 22), ("win", 40), ("loss", 70), ("loss", 80)]
NOW = sc.T0 + timedelta(days=30)


class WalkSource:
    venue = "binance"

    def __init__(self, candles: list[Candle]) -> None:
        self.rows = [*sc.flat(30, start=-30), *candles]
        self.calls = 0

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        self.calls += 1
        rows = [replace(c, timeframe=timeframe) for c in self.rows if timeframe == "1h"]
        return [c for c in rows if since is None or c.open_time >= since][:limit]

    def market_rules(self, symbol: str) -> MarketRules:
        return sc.RULES


def _profile(mode: str = "script") -> None:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    folder = paths.skills / "tiny-breakout"
    folder.mkdir()
    (folder / "SKILL.md").write_text(sc.SKILL.format(name="tiny-breakout", mode=mode))


def _request(*grid: str, **kw: object) -> HarnessRequest:
    base = BacktestRequest(
        profile="demo", strategy="tiny-breakout", start=sc.START, end=sc.T0 + H * 92,
        slippage_bps=D(0),
    )  # fmt: skip
    return HarnessRequest(base=base, grid=grid, **{"min_trades": 0, **kw})  # type: ignore[arg-type]


def _sweep(source: WalkSource, request: HarnessRequest, **kw: object) -> tuple[int, str]:
    lines: list[str] = []
    code = sweep_profile(request, source=source, write=lines.append, now=lambda: NOW, **kw)  # type: ignore[arg-type]
    return code, "\n".join(lines)


def _walk(source: WalkSource, request: HarnessRequest, **kw: object) -> tuple[int, str]:
    lines: list[str] = []
    plan = WalkForwardPlan(train=H * 48, test=H * 24)
    code = walkforward_profile(
        request,
        plan,
        source=source,
        write=lines.append,
        now=lambda: NOW,
        **kw,  # type: ignore[arg-type]
    )
    return code, "\n".join(lines)


def _strings_only(node: object, path: str = "") -> list[str]:
    """Jalur nilai float di JSON: uang dan rasio harus string Decimal, bukan angka biner."""
    if isinstance(node, float):
        return [path]
    if isinstance(node, dict):
        return [p for k, v in node.items() for p in _strings_only(v, f"{path}.{k}")]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(node, list):
        return [p for i, v in enumerate(node) for p in _strings_only(v, f"{path}[{i}]")]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    return []


def test_parse_span() -> None:
    assert parse_span("90d") == timedelta(days=90)
    assert parse_span("12h") == timedelta(hours=12)
    assert parse_span("2w") == timedelta(weeks=2)
    for bad in ("", "d", "0d", "-3d", "3m", "1.5d"):
        with pytest.raises(ValueError, match="span"):
            parse_span(bad)


def test_sweep_text_csv_and_single_data_load(tmp_path: Path) -> None:
    _profile()
    source = WalkSource(walk.script(PLAN[:2], total=68))
    out_csv = tmp_path / "sweep.csv"

    code, out = _sweep(
        source, replace(_request("sizing.pct=1,1.5,2"), base=replace(
            _request().base, end=sc.T0 + H * 68)), csv_path=out_csv,
    )  # fmt: skip

    assert code == 0, out
    assert "IN-SAMPLE" in out
    assert "best: sizing.pct=2" in out
    with out_csv.open(encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    assert rows[0][:3] == ["rank", "params", "eligible"]
    assert rows[1][:2] == ["1", "sizing.pct=2"]
    assert len(rows) == 4
    calls = source.calls
    _sweep(source, _request("sizing.pct=1,1.5,2"))
    assert source.calls <= calls + 2  # riwayat sudah di cache; hanya sisa rentang yang diambil


def test_sweep_json_uses_decimal_strings() -> None:
    _profile()

    code, out = _sweep(WalkSource(walk.script(PLAN, total=92)), _request("sizing.pct=1,2"),
                       as_json=True)  # fmt: skip

    assert code == 0, out
    data = json.loads(out, parse_float=float)
    assert _strings_only(data) == []
    first = data["rows"][0]["metrics"]
    assert isinstance(first["end_equity"], str)
    assert D(first["end_equity"]) > 0
    assert data["in_sample"] is True


def test_walkforward_text_headline_is_out_of_sample_only() -> None:
    _profile()

    code, out = _walk(WalkSource(walk.script(PLAN, total=92)), _request("sizing.pct=1,1.5,2"))

    assert code == 0, out
    lines = out.splitlines()
    headline = next(i for i, line in enumerate(lines) if line.startswith("OUT-OF-SAMPLE"))
    diagnostic = next(i for i, line in enumerate(lines) if "DIAGNOSTIC" in line)
    assert headline < diagnostic
    assert "buy & hold" in lines[headline + 1]
    assert "sizing.pct=2" in out
    assert "fewer than 10" in out


def test_walkforward_json_is_decimal_strings_with_baselines() -> None:
    _profile(mode="llm_full")

    code, out = _walk(WalkSource(walk.script(PLAN, total=92)), _request("sizing.pct=1,2"),
                      as_json=True)  # fmt: skip

    assert code == 0, out
    data = json.loads(out, parse_float=float)
    assert _strings_only(data) == []
    assert data["kind"] == "walkforward"
    assert isinstance(data["out_of_sample"]["net_return_pct"], str)
    assert data["baselines"]["buy_and_hold_pct"] is not None
    assert "only the script part" in data["baselines"]["script_version"]["note"]
    assert data["windows"][0]["chosen"] == {"sizing.pct": "2"}


@pytest.mark.parametrize(
    ("grid", "message"),
    [
        (("stop.pct=" + ",".join(str(n) for n in range(1, 16)), "signals.0.lookback="
          + ",".join(str(n) for n in range(2, 16))), "exceed the limit of 200"),
        (("name=x",), "cannot be swept"),
    ],
)  # fmt: skip
def test_bad_grid_is_an_error(grid: tuple[str, ...], message: str) -> None:
    _profile()

    code, out = _sweep(WalkSource(walk.script(PLAN, total=92)), _request(*grid))

    assert code == 1
    assert message in out


def test_walkforward_span_must_fit_the_timeframe() -> None:
    _profile()
    lines: list[str] = []

    code = walkforward_profile(
        _request(), WalkForwardPlan(train=timedelta(minutes=90), test=H * 24),
        source=WalkSource(walk.script(PLAN, total=92)), write=lines.append, now=lambda: NOW,
    )  # fmt: skip

    assert code == 1
    assert "multiple of the strategy timeframe" in "\n".join(lines)


def test_from_must_be_aligned_to_the_timeframe() -> None:
    _profile()
    request = _request("sizing.pct=1,2")
    misaligned = replace(
        request, base=replace(request.base, start=sc.START + timedelta(minutes=30))
    )

    code, out = _sweep(WalkSource(walk.script(PLAN, total=92)), misaligned)

    assert code == 1
    assert "not aligned to the strategy timeframe (1h)" in out
    assert "2026-01-01T20:00:00+00:00" in out


def test_cli_sweep_and_walkforward(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _profile()
    source = WalkSource(walk.script(PLAN, total=92))
    monkeypatch.setattr(command, "public_source", lambda *_a, **_kw: source)
    common = ["--profile", "demo", "--from", "2026-01-01T20:00", "--to", "2026-01-04T20:00",
              "--slippage-bps", "0", "--grid", "sizing.pct=1,2", "--min-trades", "0"]  # fmt: skip

    swept = cli.invoke(app, ["backtest", "sweep", "tiny-breakout", *common, "--json",
                             "--csv", str(tmp_path / "s.csv")])  # fmt: skip
    walked = cli.invoke(app, ["backtest", "walkforward", "tiny-breakout", *common,
                              "--train", "48h", "--test", "24h", "--objective", "sharpe",
                              "--max-dd", "15", "--json"])  # fmt: skip
    single = cli.invoke(app, ["backtest", "tiny-breakout", "--profile", "demo", "--from",
                              "2026-01-01T20:00", "--to", "2026-01-02", "--json"])  # fmt: skip

    assert swept.exit_code == 0, swept.output
    assert json.loads(swept.output)["kind"] == "sweep"
    assert (tmp_path / "s.csv").exists()
    assert walked.exit_code == 0, walked.output
    data = json.loads(walked.output)
    assert data["objective"] == "sharpe"
    assert data["max_drawdown_pct"] == "15"
    assert single.exit_code == 0, single.output
    assert "metrics" in json.loads(single.output)  # perilaku run tunggal tidak berubah


def test_cli_rejects_bad_harness_options() -> None:
    _profile()
    base = ["--profile", "demo", "--from", "2026-01-01", "--to", "2026-01-04"]

    bad_span = cli.invoke(app, ["backtest", "walkforward", "x", *base, "--train", "9x",
                                "--test", "1d"])  # fmt: skip
    bad_objective = cli.invoke(app, ["backtest", "sweep", "x", *base, "--grid", "stop.pct=1",
                                     "--objective", "profit"])  # fmt: skip
    no_grid = cli.invoke(app, ["backtest", "sweep", "x", *base])
    bad_jobs = cli.invoke(app, ["backtest", "sweep", "x", *base, "--grid", "stop.pct=1",
                                "--jobs", "0"])  # fmt: skip

    assert bad_span.exit_code == 1
    assert "span" in bad_span.output
    assert bad_objective.exit_code == 1
    assert "objective" in bad_objective.output
    assert no_grid.exit_code == 1
    assert "--grid" in no_grid.output
    assert bad_jobs.exit_code == 1
    assert "--jobs" in bad_jobs.output
