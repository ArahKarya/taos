"""Q1 §2 (B64): `taos backtest trials` mendaftar percobaan dan total per strategi."""

import json
from contextlib import closing
from datetime import UTC, datetime

from typer.testing import CliRunner

from taos.cli import app
from taos.config.profile import init_profile
from taos.eval.trials import Trial, record_trial
from taos.journal import db

cli = CliRunner()
NOW = datetime(2026, 11, 13, tzinfo=UTC)


def _seed() -> None:
    paths = init_profile("demo").paths
    with closing(db.open_database(paths.state_db, "state")) as conn:
        for strategy, sha, grid, configs in (
            ("ema", "a" * 64, "", 1),
            ("ema", "b" * 64, "x=1,2", 2),
            ("ema", "a" * 64, "", 1),
            ("rsi", "c" * 64, "", 1),
        ):
            record_trial(conn, Trial(strategy, sha, grid, configs, "run", "cli",
                                     "2026-01-01/2026-02-01"), now=NOW)  # fmt: skip


def test_trials_json_lists_rows_and_totals() -> None:
    _seed()

    result = cli.invoke(app, ["backtest", "trials", "--profile", "demo", "--json"])

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert len(data["trials"]) == 4
    assert data["totals"] == {"ema": 3, "rsi": 1}


def test_trials_filter_and_text() -> None:
    _seed()

    result = cli.invoke(app, ["backtest", "trials", "--profile", "demo", "--strategy", "ema"])

    assert result.exit_code == 0, result.output
    assert "rsi" not in result.output
    assert "ema: 3 trials" in result.output
    assert result.output.count("aaaaaaaaaaaa") == 2


def test_trials_without_state_db_is_empty() -> None:
    paths = init_profile("demo").paths
    paths.state_db.unlink(missing_ok=True)

    result = cli.invoke(app, ["backtest", "trials", "--profile", "demo", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["trials"] == []
    assert not paths.state_db.exists()  # daftar tidak membuat DB


def test_trials_unknown_profile() -> None:
    result = cli.invoke(app, ["backtest", "trials", "--profile", "ghost"])

    assert result.exit_code == 1
    assert "not found" in result.output
