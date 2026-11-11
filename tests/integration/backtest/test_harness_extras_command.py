"""`taos backtest walkforward --holdout --csv` dan fee bawaan per venue (F8, B48)."""

import csv
import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos.backtest import command
from taos.backtest.command import BacktestRequest
from taos.backtest.fees import default_fee
from taos.backtest.harness import WalkForwardPlan
from taos.backtest.harness_command import HarnessRequest, sweep_profile, walkforward_profile
from taos.backtest.harness_csv import WALKFORWARD_CSV_HEADER
from taos.cli import app
from taos.config.profile import init_profile
from taos.config.schema import TaosConfig
from tests.integration.backtest import scenario as sc
from tests.integration.backtest import walk
from tests.integration.backtest.test_harness_command import WalkSource

D = Decimal
H = sc.HOUR
cli = CliRunner()
PLAN = [("win", 22), ("win", 40), ("loss", 70), ("loss", 80)]
NOW = sc.T0 + timedelta(days=30)
_NUMERIC = frozenset(
    name for name in WALKFORWARD_CSV_HEADER
    if name.endswith(("_pct", "_trades", "_fees", "_equity", "_ratio", "_closes", "_rank"))
)  # fmt: skip


def _profile(venue: str = "") -> None:
    paths = init_profile("demo").paths
    paths.config.write_text(
        f"equity_allocation: 1000\n{venue}risk:\n  allowlist:\n    paper: [BTC/USDT]\n",
        encoding="utf-8",
    )
    folder = paths.skills / "tiny-breakout"
    folder.mkdir()
    (folder / "SKILL.md").write_text(sc.SKILL.format(name="tiny-breakout", mode="script"))


def _request(*grid: str, fee: Decimal | None = None) -> HarnessRequest:
    base = BacktestRequest(
        profile="demo", strategy="tiny-breakout", start=sc.START, end=sc.T0 + H * 92,
        slippage_bps=D(0),
    )  # fmt: skip
    return HarnessRequest(base=base, grid=grid, min_trades=0, fee_bps=fee)


def _walk(request: HarnessRequest, plan: WalkForwardPlan, **kw: object) -> tuple[int, str]:
    lines: list[str] = []
    source = WalkSource(walk.script(PLAN, total=92))
    code = walkforward_profile(
        request, plan, source=source, write=lines.append, now=lambda: NOW,
        **kw,  # type: ignore[arg-type]
    )  # fmt: skip
    return code, "\n".join(lines)


# --- fee bawaan per venue ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("venue", "base", "fee", "label"),
    [
        ({"type": "paper"}, "USDT", "10", "Binance spot taker"),
        ({"type": "paper", "exchange": "indodax"}, "IDR", "20", "Indodax spot taker"),
        ({"type": "paper", "market": "perp"}, "USDT", "4.5", "Hyperliquid perps taker"),
        ({"type": "paper", "chain": "solana"}, "USDT", "30", "DEX solana"),
    ],
)
def test_default_fee_follows_the_paper_venue(
    venue: dict[str, str], base: str, fee: str, label: str
) -> None:
    config = TaosConfig.model_validate(
        {"equity_allocation": "1000", "base_currency": base, "venues": {"paper": venue}}
    )

    value, source = default_fee(config)

    assert value == D(fee)
    assert source.startswith("venue default")
    assert label in source


def test_walkforward_uses_the_venue_fee_unless_given() -> None:
    _profile(venue="venues:\n  paper:\n    type: paper\n    market: perp\n")
    plan = WalkForwardPlan(train=H * 48, test=H * 24)

    code, out = _walk(_request("sizing.pct=1,2"), plan, as_json=True)
    text_code, text = _walk(_request("sizing.pct=1,2"), plan)
    given_code, given = _walk(_request("sizing.pct=1,2", fee=D(7)), plan, as_json=True)

    assert code == text_code == given_code == 0, out + text + given
    data = json.loads(out)
    assert data["fee_bps"] == "4.5"
    assert data["fee_source"].startswith("venue default (paper: Hyperliquid perps taker")
    assert "fee 4.5 bps (venue default" in text.splitlines()[1]
    assert json.loads(given)["fee_bps"] == "7"
    assert json.loads(given)["fee_source"] == "--fee-bps"


def test_sweep_header_prints_the_fee() -> None:
    _profile()
    lines: list[str] = []

    code = sweep_profile(
        _request("sizing.pct=1,2"), source=WalkSource(walk.script(PLAN, total=92)),
        write=lines.append, now=lambda: NOW,
    )  # fmt: skip

    assert code == 0, lines
    assert "fee 10 bps (venue default (paper: Binance spot taker))" in lines[1]


# --- CSV walk-forward -------------------------------------------------------------------------


def test_walkforward_csv_has_one_row_per_window_and_the_holdout(tmp_path: Path) -> None:
    _profile()
    path = tmp_path / "wf.csv"
    plan = WalkForwardPlan(train=H * 24, test=H * 24, holdout=H * 24)

    code, out = _walk(_request("sizing.pct=1,1.5,2"), plan, csv_path=path)

    assert code == 0, out
    with path.open(encoding="utf-8") as handle:
        rows = [dict(zip(WALKFORWARD_CSV_HEADER, r, strict=True)) for r in csv.reader(handle)]
    header, window, holdout = rows
    assert tuple(header) == tuple(header.values())  # baris pertama = header
    assert (window["kind"], window["window"], window["status"]) == ("window", "1", "ok")
    assert window["chosen"] == "sizing.pct=2"
    assert window["test_start"] == "2026-01-02T20:00:00+00:00"
    assert "few_trades" in window["flags"].split(";")
    assert (holdout["kind"], holdout["window"], holdout["chosen"]) == (
        "holdout",
        "1",
        "sizing.pct=2",
    )
    assert holdout["train_return_pct"] == ""  # holdout tidak punya periode seleksi sendiri
    assert D(holdout["test_return_pct"]) < 0
    for row in (window, holdout):
        for name in _NUMERIC:
            value = row[name]
            assert value == "" or (D(value).is_finite() and "E" not in value.upper()), name
    assert "HOLDOUT" in out


def test_cli_walkforward_holdout_and_csv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _profile()
    source = WalkSource(walk.script(PLAN, total=92))
    monkeypatch.setattr(command, "public_source", lambda *_a, **_kw: source)
    path = tmp_path / "wf.csv"
    args = ["backtest", "walkforward", "tiny-breakout", "--profile", "demo", "--from",
            "2026-01-01T20:00", "--to", "2026-01-04T20:00", "--slippage-bps", "0",
            "--grid", "sizing.pct=1,2", "--min-trades", "0", "--train", "24h", "--test", "24h",
            "--holdout", "24h", "--csv", str(path), "--json"]  # fmt: skip

    walked = cli.invoke(app, args)
    bad = cli.invoke(app, [*args[:-5], "--holdout", "90m"])

    assert walked.exit_code == 0, walked.output
    data = json.loads(walked.output)
    assert data["holdout"]["period"] == ["2026-01-03T20:00:00+00:00", "2026-01-04T20:00:00+00:00"]
    assert data["fee_source"].startswith("venue default")
    assert path.exists()
    assert bad.exit_code == 1
    assert "span" in bad.output
