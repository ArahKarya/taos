"""FR-EVAL-04: `taos profile promote` menampilkan metrik FR-EVAL-02 per strategi dan baseline-nya,
dan memperingatkan (tanpa memblokir) strategi LLM yang tidak mengalahkan versi `script`-nya."""

import shutil
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from typer.testing import CliRunner

from taos.cli import app
from taos.config.profile import init_profile, profile_paths
from taos.journal import db
from taos.oms.journal import OmsJournal
from taos.promote import promote
from taos.promote_eval import EvalRequest, evaluate, render_evaluation
from taos.report import ReportRequest, build_report
from tests.integration.backtest import scenario as sc
from tests.integration.backtest.test_command import ScenarioSource
from tests.integration.test_promote import _paper, _shadow, _signal
from tests.integration.test_report import PNL_STOP, _journal, close

D = Decimal
cli = CliRunner()
EARLY = datetime(2026, 1, 1, tzinfo=UTC)
SKILL = "ema-trend-4h"


def _mode(profile: str, mode: str) -> None:
    path = profile_paths(profile).skills / SKILL / "SKILL.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("decision_mode: script", f"decision_mode: {mode}"), "utf-8")


def _script_twin(*, extra_llm_cost: str | None = None) -> None:
    """Profil `demo-script`: journal yang sama, strategi dalam `decision_mode: script`."""
    shutil.copytree(profile_paths("demo").root, profile_paths("demo-script").root)
    if extra_llm_cost is None:
        return
    conn = db.open_database(profile_paths("demo-script").trades_db, "trades")
    journal = OmsJournal(conn)
    sid = journal.ensure_strategy(SKILL, "1.0.0", created_by="operator")
    conn.execute(
        "INSERT INTO llm_costs (id, session_id, strategy_id, model, task, input_tokens,"
        " output_tokens, cost_usd, at) VALUES ('x', 's', ?, 'm', 'agent', 1, 1, ?, ?)",
        (sid, extra_llm_cost, datetime.now(UTC).isoformat()),
    )
    conn.close()


def _evaluate(script_profile: str | None = None):  # type: ignore[no-untyped-def]
    request = EvalRequest("demo", since=EARLY, until=datetime.now(UTC),
                          script_profile=script_profile, baselines=False)  # fmt: skip
    return evaluate(request)


def test_metrics_table_per_strategy_reuses_the_report_numbers() -> None:
    _journal()
    _mode("demo", "llm_filter")

    result = _evaluate()

    [line] = result.strategies
    assert line.name == SKILL
    assert line.decision_mode == "llm_filter"
    expected = build_report(
        ReportRequest("demo", strategy=SKILL, since=EARLY, baselines=False),
        source=None, now=datetime.now(UTC),
    ).metrics  # fmt: skip
    assert line.report.metrics == expected
    assert close(line.report.metrics.net_return_pct, (PNL_STOP - D("0.30")) / 1000 * 100)
    text = "\n".join(render_evaluation(result))
    for label in ("net return", "max drawdown", "Sharpe", "expectancy", "win rate", "trades",
                  "LLM cost", "LLM cost per trade"):  # fmt: skip
        assert label in text


def test_llm_strategy_without_a_recorded_script_run_says_so_and_warns() -> None:
    _journal()
    _mode("demo", "llm_filter")

    result = _evaluate()

    [line] = result.strategies
    assert line.script is None
    assert "no script baseline recorded" in line.script_note
    assert line.warning is not None
    assert "cannot confirm" in line.warning
    assert "no script baseline recorded" in "\n".join(render_evaluation(result))


def test_llm_strategy_that_does_not_beat_its_script_twin_is_warned() -> None:
    _journal()
    _script_twin()
    _mode("demo", "llm_filter")  # demo-script tetap script

    [line] = _evaluate("demo-script").strategies

    assert line.script is not None
    assert line.script.net_return_pct == line.report.metrics.net_return_pct
    assert line.warning is not None
    assert "does not beat its script version" in line.warning


def test_llm_strategy_that_beats_its_script_twin_after_costs_is_not_warned() -> None:
    _journal()
    _script_twin(extra_llm_cost="5.00")
    _mode("demo", "llm_full")

    [line] = _evaluate("demo-script").strategies

    assert line.script is not None
    assert line.report.metrics.net_return_pct > line.script.net_return_pct
    assert line.warning is None


def test_script_profile_running_the_llm_mode_is_not_a_script_baseline() -> None:
    _journal()
    _script_twin()
    _mode("demo", "llm_filter")
    _mode("demo-script", "llm_filter")

    [line] = _evaluate("demo-script").strategies

    assert line.script is None
    assert "no script baseline recorded" in line.script_note
    assert "llm_filter" in line.script_note


def test_script_profile_that_never_ran_the_strategy_is_not_a_script_baseline() -> None:
    _journal()
    init_profile("demo-script")
    _mode("demo", "llm_filter")

    [line] = _evaluate("demo-script").strategies

    assert line.script is None
    assert "no script baseline recorded" in line.script_note


def test_script_strategy_is_its_own_baseline_and_never_warned() -> None:
    _journal()

    [line] = _evaluate().strategies

    assert line.decision_mode == "script"
    assert line.warning is None
    assert "its own script version" in line.script_note


def test_strategy_without_skill_file_is_shown_without_a_guessed_warning() -> None:
    _journal()
    shutil.rmtree(profile_paths("demo").skills / SKILL)

    result = _evaluate()

    [line] = result.strategies
    assert line.decision_mode is None
    assert line.warning is None
    assert "decision mode unknown" in "\n".join(render_evaluation(result))


def test_buy_and_hold_comes_from_the_report_baseline() -> None:
    _journal()
    folder = profile_paths("demo").skills / SKILL
    (folder / "SKILL.md").write_text(sc.SKILL.format(name=SKILL, mode="llm_filter"), "utf-8")
    until = sc.T0 + sc.HOUR * 24

    result = evaluate(
        EvalRequest("demo", since=sc.START, until=until),
        source=ScenarioSource(sc.stop_case()),
    )

    expected = build_report(
        ReportRequest("demo", strategy=SKILL, since=sc.START),
        source=ScenarioSource(sc.stop_case()), now=until,
    )  # fmt: skip
    [line] = result.strategies
    assert expected.buy_and_hold_pct is not None
    assert line.report.buy_and_hold_pct == expected.buy_and_hold_pct
    assert line.report.script_return_pct == expected.script_return_pct
    text = "\n".join(render_evaluation(result))
    assert "buy & hold" in text
    # Backtest bukan run berdampingan: ditampilkan sebagai perkiraan, tidak dipakai peringatan.
    assert "approximation" in text
    assert line.warning is not None


def test_warning_does_not_block_a_promotion_that_meets_the_rules() -> None:
    _shadow()
    _paper()
    _signal("shadowp", "binance", "approved")
    _signal("paperp", "paper", "approved")
    _mode("shadowp", "llm_filter")

    result = promote("shadowp", paper_profile="paperp", yes=True,
                     now=lambda: datetime(2026, 11, 20, tzinfo=UTC))  # fmt: skip

    assert result.evaluation is not None
    [line] = result.evaluation.strategies
    assert line.warning is not None
    assert result.ready
    assert result.applied


def test_good_evaluation_does_not_allow_a_promotion_that_fails_the_rules() -> None:
    _shadow(days=1)
    _signal("shadowp", "binance", "approved")

    result = promote("shadowp", yes=True, now=lambda: datetime(2026, 11, 20, tzinfo=UTC))

    assert result.evaluation is not None
    assert all(line.warning is None for line in result.evaluation.strategies)
    assert not result.ready
    assert not result.applied


def test_paper_without_activity_explains_the_empty_evaluation() -> None:
    _paper()

    result = promote("paperp", now=lambda: datetime(2026, 11, 20, tzinfo=UTC))

    assert result.evaluation is not None
    assert result.evaluation.strategies == ()
    assert "no trading activity" in "\n".join(render_evaluation(result.evaluation))


def test_promote_cli_prints_the_evaluation_and_warning() -> None:
    _journal()
    _mode("demo", "llm_filter")

    out = cli.invoke(app, ["profile", "promote", "--profile", "demo", "--no-baselines"])

    assert "Evaluation" in out.output, out.output
    assert "WARNING" in out.output
    assert "no script baseline recorded" in out.output
    assert out.exit_code == 1  # paper belum 14 hari: aturan lama, bukan karena peringatan


def test_shadow_period_is_the_last_shadow_days() -> None:
    _shadow()
    _signal("shadowp", "binance", "approved")
    now = datetime(2026, 11, 20, tzinfo=UTC)

    result = promote("shadowp", now=lambda: now)

    assert result.evaluation is not None
    assert result.evaluation.since == now - timedelta(days=7)
