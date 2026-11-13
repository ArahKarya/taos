"""Q1 §2 (B64): walk-forward dinilai HANYA dari trade out-of-sample; sweep dicatat tanpa nilai."""

import json
from contextlib import closing
from datetime import timedelta
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from taos.backtest import command
from taos.backtest.command import BacktestRequest
from taos.backtest.edge import EdgeOptions
from taos.backtest.harness import WalkForwardPlan
from taos.backtest.harness_command import HarnessRequest, sweep_profile, walkforward_profile
from taos.cli import app
from taos.config.profile import ProfilePaths, init_profile
from taos.eval.significance import default_seed
from taos.eval.trials import grid_key, list_trials
from taos.journal import db
from tests.integration.backtest import scenario as sc
from tests.integration.backtest import walk
from tests.integration.backtest.test_harness_command import PLAN, WalkSource

D = Decimal
H = sc.HOUR
NOW = sc.T0 + timedelta(days=30)
cli = CliRunner()
# Tiga trade di train [20, 68), satu di test [68, 92): in-sample dan out-of-sample berbeda jumlah.
SPLIT = [("win", 22), ("win", 32), ("win", 45), ("loss", 75)]


def _profile() -> ProfilePaths:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    folder = paths.skills / "tiny-breakout"
    folder.mkdir()
    (folder / "SKILL.md").write_text(sc.SKILL.format(name="tiny-breakout", mode="script"))
    return paths


def _request(*grid: str) -> HarnessRequest:
    base = BacktestRequest(profile="demo", strategy="tiny-breakout", start=sc.START,
                           end=sc.T0 + H * 92, slippage_bps=D(0))  # fmt: skip
    return HarnessRequest(base=base, grid=grid, min_trades=0)


def _walk(
    *grid: str,
    edge: EdgeOptions | None = None,
    as_json: bool = True,
    plan: list[tuple[str, int]] | None = None,
) -> list[str]:
    lines: list[str] = []
    script = walk.script(plan or PLAN, total=92)
    code = walkforward_profile(
        _request(*grid), WalkForwardPlan(train=H * 48, test=H * 24),
        source=WalkSource(script), write=lines.append, as_json=as_json,
        now=lambda: NOW, edge=edge or EdgeOptions(),
    )  # fmt: skip
    assert code == 0, lines
    return lines


def _rows(paths: ProfilePaths) -> list[dict[str, object]]:
    with closing(db.open_database(paths.state_db, "state")) as conn:
        return list_trials(conn, "tiny-breakout")


def test_walkforward_uses_only_out_of_sample_trades() -> None:
    _profile()

    data = json.loads("\n".join(_walk("sizing.pct=1,2", plan=SPLIT)))

    oos = sum(w["out_of_sample"]["trades"] for w in data["windows"] if w["out_of_sample"])
    in_sample = sum(w["diagnostic"]["in_sample_trades"] or 0 for w in data["windows"])
    sig = data["significance"]
    assert sig["trades"] + sig["excluded"] == oos
    assert oos != in_sample  # skenario ini membedakan keduanya
    assert data["trial"] == {"spec_sha": data["trial"]["spec_sha"],
                             "grid_key": grid_key({"sizing.pct": ["1", "2"]}), "configs": 2,
                             "kind": "walkforward"}  # fmt: skip
    assert sig["trials"] == 2


def test_walkforward_prices_cover_only_the_out_of_sample_period() -> None:
    _profile()

    data = json.loads("\n".join(_walk("sizing.pct=1,2", edge=EdgeOptions(record=False))))

    start = data["windows"][0]["test"][0]
    end = data["windows"][-1]["test"][1]
    trades = data["significance"]["trades"] + data["significance"]["excluded"]
    assert data["significance"]["seed"] == str(default_seed("tiny-breakout", "1.0.0", start, end,
                                                            trades))  # fmt: skip


def test_walkforward_records_a_trial_and_prints_the_line() -> None:
    paths = _profile()

    lines = _walk("sizing.pct=1,2", as_json=False)

    assert any(line.startswith("Edge vs random:") for line in lines)
    rows = _rows(paths)
    assert [(r["kind"], r["configs"], r["source"]) for r in rows] == [("walkforward", 2, "cli")]


def test_sweep_has_no_significance_but_is_recorded() -> None:
    paths = _profile()
    lines: list[str] = []

    code = sweep_profile(_request("sizing.pct=1,1.5,2"), source=WalkSource(walk.script(PLAN,
                         total=92)), write=lines.append, as_json=True, now=lambda: NOW)  # fmt: skip

    assert code == 0, lines
    data = json.loads("\n".join(lines))
    assert "significance" not in data
    assert data["trial"]["kind"] == "sweep"
    assert data["trial"]["configs"] == 3
    rows = _rows(paths)
    assert [(r["kind"], r["configs"]) for r in rows] == [("sweep", 3)]
    # Walk-forward dengan grid yang sama sesudahnya bukan hipotesis baru.
    walked = json.loads("\n".join(_walk("sizing.pct=1,1.5,2")))
    assert walked["significance"]["trials"] == 3


def test_sweep_no_record() -> None:
    paths = _profile()

    code = sweep_profile(_request("sizing.pct=1,2"), source=WalkSource(walk.script(PLAN,
                         total=92)), write=lambda _l: None, now=lambda: NOW,
                         edge=EdgeOptions(record=False))  # fmt: skip

    assert code == 0
    assert _rows(paths) == []


def test_cli_walkforward_and_sweep_no_record(monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _profile()
    monkeypatch.setattr(command, "public_source",
                        lambda *_a, **_kw: WalkSource(walk.script(PLAN, total=92)))  # fmt: skip
    common = ["tiny-breakout", "--profile", "demo", "--from", "2026-01-01T20:00", "--to",
              "2026-01-04T20:00", "--slippage-bps", "0", "--min-trades", "0", "--json",
              "--no-record"]  # fmt: skip

    walked = cli.invoke(app, ["backtest", "walkforward", *common, "--train", "48h", "--test",
                              "24h", "--mc-runs", "100", "--seed", "3"])  # fmt: skip
    swept = cli.invoke(app, ["backtest", "sweep", *common, "--grid", "sizing.pct=1,2"])

    assert walked.exit_code == 0, walked.output
    assert swept.exit_code == 0, swept.output
    sig = json.loads(walked.output)["significance"]
    assert (sig["runs"], sig["seed"]) == (100, "3")
    assert _rows(paths) == []
