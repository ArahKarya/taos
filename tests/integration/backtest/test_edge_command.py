"""Q1 §2 (B64): `taos backtest run` menilai edge vs entry acak dan mencatat percobaannya."""

import json
from contextlib import closing
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos.backtest import command
from taos.backtest.command import BacktestRequest, backtest_profile
from taos.backtest.edge import EdgeOptions
from taos.cli import app
from taos.config.profile import ProfilePaths, init_profile
from taos.domain.types import Candle
from taos.eval.significance import default_seed
from taos.eval.trials import Trial, count_trials, list_trials, record_trial, spec_sha
from taos.journal import db
from tests.integration.backtest import scenario as sc
from tests.integration.backtest.test_command import ScenarioSource

D = Decimal
cli = CliRunner()
NOW = sc.T0 + timedelta(days=30)


def _profile() -> ProfilePaths:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    folder = paths.skills / "tiny-breakout"
    folder.mkdir()
    (folder / "SKILL.md").write_text(sc.SKILL.format(name="tiny-breakout", mode="script"))
    return paths


def _skill_text(paths: ProfilePaths) -> str:
    return (paths.skills / "tiny-breakout" / "SKILL.md").read_text(encoding="utf-8")


def _run(
    candles: list[Candle] | None = None, *, edge: EdgeOptions | None = None, **kw: object
) -> tuple[int, dict[str, object]]:
    values: dict[str, object] = {"profile": "demo", "strategy": "tiny-breakout",
                                 "start": sc.START, "end": sc.T0 + sc.HOUR * 24,
                                 "slippage_bps": D(0), **kw}  # fmt: skip
    lines: list[str] = []
    code = backtest_profile(
        BacktestRequest(**values),  # type: ignore[arg-type]
        source=ScenarioSource(candles if candles is not None else sc.stop_case()),
        write=lines.append, as_json=True, now=lambda: NOW, edge=edge or EdgeOptions(),
    )  # fmt: skip
    return code, json.loads("\n".join(lines)) if code == 0 else {"error": lines}


def _trials(paths: ProfilePaths) -> list[dict[str, object]]:
    with closing(db.open_database(paths.state_db, "state")) as conn:
        return list_trials(conn, "tiny-breakout")


def test_run_json_has_significance_and_trial_blocks() -> None:
    paths = _profile()

    code, data = _run()

    assert code == 0, data
    trial = data["trial"]
    assert trial == {"spec_sha": spec_sha(_skill_text(paths)), "grid_key": "", "configs": 1,
                     "kind": "run"}  # fmt: skip
    sig = data["significance"]
    assert isinstance(sig, dict)
    assert sig["trades"] == 1  # satu trade tertutup (stop)
    assert sig["runs"] == 1000
    assert sig["trials"] == 1
    assert sig["status"] == "insufficient"
    assert sig["seed"] == str(
        default_seed(
            "tiny-breakout", "1.0.0", sc.START.isoformat(), (sc.T0 + sc.HOUR * 24).isoformat(), 1
        )
    )
    # ret = pnl / notional masuk: stop 10 % di bawah 103, ditambah fee 2 x 10 bps.
    assert D(sig["observed_pct"]) == pytest.approx(D("-10.2"), abs=D("0.1"))  # type: ignore[arg-type]


def test_open_trades_are_excluded() -> None:
    _profile()
    rising = [*sc.flat(sc.WARMUP), sc.bar(20, "100", "102.5", "99.5", "102"),
              sc.bar(21, "103", "104", "101", "103.5"), sc.bar(22, "103.5", "106", "103", "105"),
              sc.bar(23, "105", "108", "104", "107")]  # fmt: skip

    code, data = _run(rising)

    assert code == 0, data
    assert data["trades"][0]["exit_reason"] == "open"  # type: ignore[index]
    sig = data["significance"]
    assert sig["trades"] == 0  # type: ignore[index]
    assert sig["p_value"] is None  # type: ignore[index]


def test_run_records_a_cli_trial_unless_no_record() -> None:
    paths = _profile()

    _run(edge=EdgeOptions(record=False))
    assert _trials(paths) == []

    _run()
    rows = _trials(paths)
    assert len(rows) == 1
    assert rows[0]["source"] == "cli"
    assert rows[0]["kind"] == "run"
    assert rows[0]["spec_sha"] == spec_sha(_skill_text(paths))
    assert rows[0]["period"] == f"{sc.START.isoformat()}/{(sc.T0 + sc.HOUR * 24).isoformat()}"


def test_reported_trials_include_the_current_attempt_once() -> None:
    paths = _profile()
    with closing(db.open_database(paths.state_db, "state")) as conn:
        record_trial(conn, Trial("tiny-breakout", "f" * 64, "stop.pct=5,10,20", 3, "sweep",
                                 "cli", "a/b"), now=NOW)  # fmt: skip

    _, first = _run()
    _, second = _run()  # hal yang sama lagi: bukan hipotesis baru

    assert first["significance"]["trials"] == 4  # type: ignore[index]
    assert second["significance"]["trials"] == 4  # type: ignore[index]
    with closing(db.open_database(paths.state_db, "state")) as conn:
        assert count_trials(conn, "tiny-breakout") == 4


def test_no_record_still_counts_the_current_attempt() -> None:
    _profile()

    _, data = _run(edge=EdgeOptions(record=False))

    assert data["significance"]["trials"] == 1  # type: ignore[index]


def test_timeframe_override_is_another_hypothesis() -> None:
    _profile()

    _run()
    _, data = _run(timeframe="1h")

    assert data["trial"]["grid_key"] == "timeframe=1h"  # type: ignore[index]
    assert data["significance"]["trials"] == 2  # type: ignore[index]


def test_seed_and_runs_options_are_reported_and_deterministic() -> None:
    _profile()

    _, first = _run(edge=EdgeOptions(runs=200, seed=7, record=False))
    _, second = _run(edge=EdgeOptions(runs=200, seed=7, record=False))

    assert first["significance"] == second["significance"]
    assert first["significance"]["seed"] == "7"  # type: ignore[index]
    assert first["significance"]["runs"] == 200  # type: ignore[index]


def test_skills_dir_hashes_the_text_actually_backtested(tmp_path: Path) -> None:
    _profile()
    staged = tmp_path / "stage" / "tiny-breakout"
    staged.mkdir(parents=True)
    text = sc.SKILL.format(name="tiny-breakout", mode="script").replace("pct: 10", "pct: 9")
    (staged / "SKILL.md").write_text(text, encoding="utf-8")

    _, data = _run(skills_dir=staged.parent, edge=EdgeOptions(record=False))

    assert data["trial"]["spec_sha"] == spec_sha(text)  # type: ignore[index]


def test_text_output_has_the_edge_line() -> None:
    _profile()
    lines: list[str] = []
    request = BacktestRequest(profile="demo", strategy="tiny-breakout", start=sc.START,
                              end=sc.T0 + sc.HOUR * 24, slippage_bps=D(0))  # fmt: skip

    backtest_profile(request, source=ScenarioSource(sc.stop_case()), write=lines.append,
                     now=lambda: NOW)  # fmt: skip

    edge = [line for line in lines if line.startswith("Edge vs random:")]
    assert len(edge) == 1
    assert "1 trades / 1 episodes" in edge[0]
    assert "not enough data" in edge[0]


def _cli(*extra: str, monkeypatch: pytest.MonkeyPatch) -> tuple[int, str]:
    monkeypatch.setattr(command, "public_source", lambda *_a, **_kw: ScenarioSource(sc.stop_case()))
    result = cli.invoke(app, ["backtest", "tiny-breakout", "--profile", "demo", "--from",
                              "2026-01-01T20:00", "--to", "2026-01-02", "--slippage-bps", "0",
                              "--json", *extra])  # fmt: skip
    return result.exit_code, result.output


def test_cli_options(monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _profile()

    code, out = _cli("--mc-runs", "100", "--seed", "42", "--no-record", monkeypatch=monkeypatch)

    assert code == 0, out
    sig = json.loads(out)["significance"]
    assert (sig["runs"], sig["seed"]) == (100, "42")
    assert _trials(paths) == []
    code, out = _cli(monkeypatch=monkeypatch)
    assert code == 0, out
    assert len(_trials(paths)) == 1


def test_cli_seed_accepts_the_reported_64_bit_digits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review M6: seed ditampilkan sebagai string desimal; angka yang sama bisa diulang di CLI."""
    _profile()
    _, out = _cli("--no-record", monkeypatch=monkeypatch)
    reported = json.loads(out)["significance"]["seed"]

    code, again = _cli("--seed", reported, "--no-record", monkeypatch=monkeypatch)

    assert code == 0, again
    assert json.loads(again)["significance"] == json.loads(out)["significance"]


@pytest.mark.parametrize("seed", ["18446744073709551616", "-1"])
def test_cli_rejects_seed_outside_64_bits(seed: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _profile()

    code, _ = _cli("--seed", seed, "--no-record", monkeypatch=monkeypatch)

    assert code != 0


@pytest.mark.parametrize("runs", ["99", "10001", "x"])
def test_cli_rejects_bad_mc_runs(runs: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _profile()

    code, out = _cli("--mc-runs", runs, monkeypatch=monkeypatch)

    assert code != 0
    assert "mc-runs" in out


def test_run_json_has_overfit_block_with_trial_count_and_seed() -> None:
    _profile()

    code, data = _run(edge=EdgeOptions(seed=9))

    assert code == 0, data
    block = data["overfit"]
    assert isinstance(block, dict)
    assert block["trades"] == 1
    assert block["dsr"]["trials"] == data["significance"]["trials"]  # type: ignore[index]
    assert block["dsr"]["probability"] is None  # satu trade: terlalu pendek  # type: ignore[index]
    assert block["monte_carlo"]["runs"] == 1000  # type: ignore[index]
    assert block["monte_carlo"]["seed"] == "9"  # type: ignore[index]
    assert D(block["monte_carlo"]["return_p50_pct"]) < 0  # type: ignore[index]


def test_overfit_is_deterministic_across_runs() -> None:
    _profile()
    _, first = _run(edge=EdgeOptions(seed=9, record=False))
    _, second = _run(edge=EdgeOptions(seed=9, record=False))
    assert first["overfit"] == second["overfit"]


def test_text_output_has_overfit_line() -> None:
    _profile()
    lines: list[str] = []
    backtest_profile(
        BacktestRequest(profile="demo", strategy="tiny-breakout", start=sc.START,
                        end=sc.T0 + sc.HOUR * 24, slippage_bps=D(0)),
        source=ScenarioSource(sc.stop_case()), write=lines.append, now=lambda: NOW,
        edge=EdgeOptions(record=False),
    )  # fmt: skip
    assert any(line.startswith("Overfit check:") for line in lines)


def test_overfit_block_has_costs_and_period() -> None:
    _profile()
    code, data = _run(edge=EdgeOptions(seed=9, record=False), fee_bps=D(12), slippage_bps=D(7))
    assert code == 0, data
    block = data["overfit"]
    assert block["fee_bps"] == "12"  # type: ignore[index]
    assert block["slippage_bps"] == "7"  # type: ignore[index]
    assert block["period"] == {"from": data["from"], "to": data["to"]}  # type: ignore[index]


def test_unexpected_overfit_error_keeps_the_result_and_records_the_trial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _profile()

    def boom(*_a: object, **_k: object) -> None:
        raise OverflowError("too big")

    monkeypatch.setattr("taos.backtest.overfit.resample", boom)

    code, data = _run()

    assert code == 0, data
    assert data["overfit"]["error"]  # type: ignore[index]
    assert data["significance"]["trials"] == 1  # type: ignore[index]
    assert len(_trials(paths)) == 1
