"""Perakitan scheduler di `taos run` (#71)."""

import threading
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from taos.config.profile import init_profile
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.scheduler.daemon import build_jobs, monitor_waker
from tests.integration.test_operator import FakeSource

OPERATOR = 42
CONFIG = (
    "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
    f"gateway:\n  telegram:\n    allowed_user_ids: [{OPERATOR}]\n    poll_interval_s: 1\n"
    "scheduler:\n  monitors:\n"
    "    - {name: btc-watch, every: 5m, symbols: [BTC/USDT], move_pct: 2}\n"
    "    - {name: eth-watch, symbols: [ETH/USDT]}\n"
)


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    paths.config.write_text(CONFIG, encoding="utf-8")
    rt = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield rt
    rt.close()


class Desk:
    def __init__(self, reason: str | None = None) -> None:
        self.calls: list[tuple[int, str]] = []
        self.reason = reason

    def wake(self, chat: int, prompt: str) -> str | None:
        self.calls.append((chat, prompt))
        return self.reason


def _queued(rt: TradingRuntime) -> list[str]:
    with closing(db.open_database(rt.paths.state_db, "state")) as conn:
        return [str(r[0]) for r in conn.execute("SELECT text FROM notify_outbox ORDER BY id")]


def test_jobs_include_reports_and_allowlisted_monitors(runtime: TradingRuntime) -> None:
    out: list[str] = []
    jobs = build_jobs(runtime.paths, runtime.config, runtime, desk=None, write=out.append)

    assert [j.name for j in jobs] == ["daily-report", "weekly-report", "monitor-btc-watch"]
    assert any("eth-watch skipped" in line and "ETH/USDT" in line for line in out)


def test_monitor_wake_notifies_and_wakes_each_operator(runtime: TradingRuntime) -> None:
    desk = Desk()
    [monitor] = [
        j
        for j in build_jobs(runtime.paths, runtime.config, runtime, desk=desk, write=print)
        if j.name.startswith("monitor")
    ]
    monitor_job = monitor.run
    outcome = monitor_job._wake(  # type: ignore[attr-defined]
        "🔔 Monitor btc-watch: BTC -3%", "prompt"
    )  # pyright: ignore[reportPrivateUsage]

    assert outcome == (True, "agent woken by btc-watch")
    assert desk.calls == [(OPERATOR, "prompt")]
    assert _queued(runtime) == ["🔔 Monitor btc-watch: BTC -3%"]


def test_monitor_wake_reports_why_the_agent_slept(runtime: TradingRuntime) -> None:
    desk = Desk(reason="LLM budget for today is used up (5 of 5 USD)")
    jobs = build_jobs(runtime.paths, runtime.config, runtime, desk=desk, write=print)
    monitor_job = jobs[-1].run

    outcome = monitor_job._wake(  # type: ignore[attr-defined]
        "s", "p"
    )  # pyright: ignore[reportPrivateUsage]

    # Budget habis: agent tidak dibangunkan, jadi pemicu TIDAK dianggap ditangani (review M3);
    # operator tetap diberi tahu.
    assert outcome[0] is False
    assert outcome[1].startswith("agent not woken: LLM budget")
    assert "Agent not woken: LLM budget" in _queued(runtime)[-1]


def test_busy_agent_is_retried_without_a_duplicate_notice(runtime: TradingRuntime) -> None:
    desk = Desk(reason="agent busy")
    jobs = build_jobs(runtime.paths, runtime.config, runtime, desk=desk, write=print)

    outcome = jobs[-1].run._wake("s", "p")  # type: ignore[attr-defined]  # pyright: ignore[reportPrivateUsage, reportFunctionMemberAccess]

    assert outcome[0] is False
    assert _queued(runtime) == []


def test_bad_monitor_duration_is_rejected_by_config() -> None:
    with pytest.raises(ValueError, match="duration"):
        TaosConfig.model_validate(
            {"scheduler": {"monitors": [{"name": "x", "every": "05m", "symbols": ["BTC/USDT"]}]}}
        )


def test_no_telegram_means_no_report_jobs() -> None:
    paths = init_profile("solo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    rt = build_paper_runtime("solo", source=FakeSource(), with_cache=False)
    try:
        assert build_jobs(paths, TaosConfig(), rt, desk=None, write=print) == []
    finally:
        rt.close()


def test_taos_run_starts_the_scheduler() -> None:
    from taos.run import RunOptions, run_profile  # noqa: PLC0415
    from tests.integration.gateway.fake_telegram import TOKEN, FakeTelegram  # noqa: PLC0415

    paths = init_profile("demo").paths
    paths.config.write_text(CONFIG, encoding="utf-8")
    paths.env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\n", encoding="utf-8")
    paths.env.chmod(0o600)
    telegram = FakeTelegram()
    stop = threading.Event()
    output: list[str] = []
    codes: list[int] = []
    thread = threading.Thread(target=lambda: codes.append(run_profile(
        RunOptions("demo", tick_interval_s=0.01), write=output.append, stop=stop,
        market_source=FakeSource(), telegram_client=telegram.client(),  # type: ignore[arg-type]
    )))  # fmt: skip
    thread.start()
    deadline = datetime.now(UTC) + timedelta(seconds=10)
    while datetime.now(UTC) < deadline and not any("Scheduled jobs" in o for o in output):
        threading.Event().wait(0.05)
    stop.set()
    thread.join(15)

    assert codes == [0], output
    line = next(o for o in output if o.startswith("Scheduled jobs"))
    assert "daily-report (0 7 * * *)" in line
    assert "monitor-btc-watch (5m)" in line
    with closing(db.open_database(paths.state_db, "state")) as conn:
        names = {str(r[0]) for r in conn.execute("SELECT name FROM scheduler_jobs")}
    assert names == {
        "daily-report",
        "weekly-report",
        "monitor-btc-watch",
        "strategy-curator",
        "data-hub",
    }


def test_jobs_command_shows_schedule_runs_and_duplicates(runtime: TradingRuntime) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from taos.cli import app  # noqa: PLC0415
    from taos.scheduler.ledger import RunLedger  # noqa: PLC0415
    from taos.scheduler.service import Scheduler  # noqa: PLC0415

    jobs = build_jobs(runtime.paths, runtime.config, runtime, desk=None, write=print)
    Scheduler(runtime.paths.state_db, jobs).close()
    ledger = RunLedger.open(runtime.paths.state_db)
    slot = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)
    ledger.claim("daily-report", slot)
    ledger.finish("daily-report", slot, "ok", "summary queued")
    ledger.close()

    result = CliRunner().invoke(app, ["jobs", "--profile", "demo"])

    assert result.exit_code == 0, result.output
    assert "daily-report" in result.output
    assert "2026-11-10 07:00 WIB  daily-report  ok  summary queued" in result.output
    assert "duplicate slots: 0" in result.output


def test_budget_refusal_is_not_consumed_and_notified_once(runtime: TradingRuntime) -> None:
    """Review M3: agent yang tidak benar-benar dibangunkan = pemicu tidak dianggap ditangani."""
    desk = Desk(reason="LLM budget for today is used up (5 of 5 USD)")
    wake = monitor_waker(runtime.paths, runtime.config, "btc-watch", desk)

    first, second = wake("s", "p"), wake("s", "p")

    assert first[0] is False
    assert second[0] is False
    assert "LLM budget" in first[1]
    assert len(_queued(runtime)) == 1  # operator diberi tahu sekali, bukan tiap run


def test_restricted_wake_without_a_restricted_desk_is_not_consumed(
    runtime: TradingRuntime,
) -> None:
    wake = monitor_waker(runtime.paths, runtime.config, "btc-watch", Desk(), restricted=True)

    consumed, detail = wake("s", "p")

    assert consumed is False
    assert "restricted agent not configured" in detail
