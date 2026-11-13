"""Job bawaan (#71): laporan harian, evaluasi mingguan, mode monitor (FR-SCH-03/04)."""

from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.autopilot.store import AutopilotStore, Decision
from taos.config.automation_schema import MonitorConfig
from taos.config.profile import ProfilePaths, init_profile
from taos.config.schema import TaosConfig
from taos.domain.types import OrderIntent, PriceQuote
from taos.journal import db
from taos.oms.journal import WIB
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.scheduler.jobs import daily_report_job, weekly_report_job
from taos.scheduler.monitor import MonitorJob
from tests.integration.test_operator import FakeSource

D = Decimal
OPERATOR = 42


def _write_config(paths: ProfilePaths, level: str = "trades") -> None:
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
        f"gateway:\n  telegram:\n    allowed_user_ids: [{OPERATOR}]\n"
        f"    notify_level: {level}\n",
        encoding="utf-8",
    )


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    _write_config(paths)
    rt = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield rt
    rt.close()


def _queued(paths: ProfilePaths) -> list[str]:
    with closing(db.open_database(paths.state_db, "state")) as conn:
        rows = conn.execute(
            "SELECT text FROM notify_outbox WHERE chat_id = ? ORDER BY id", (OPERATOR,)
        ).fetchall()
    return [str(r[0]) for r in rows]


def _buy(rt: TradingRuntime) -> None:
    intent = OrderIntent(
        venue="paper", symbol="BTC/USDT", side="buy", type="market", qty=D("0.1"),
        attached_stop_loss=D(97),
    )  # fmt: skip
    assert rt.oms.submit(intent).accepted
    rt.oms.sync()


def _next_wib_morning() -> datetime:
    """07:00 WIB besok: ringkasan untuk hari ini (WIB)."""
    local = datetime.now(UTC) + WIB
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight + timedelta(days=1, hours=7) - WIB


# --- laporan --------------------------------------------------------------------------------


def test_daily_report_job_queues_yesterdays_summary(runtime: TradingRuntime) -> None:
    _buy(runtime)
    job = daily_report_job(runtime.paths, runtime.config)
    assert job is not None
    assert job.schedule.text == "0 7 * * *"
    assert job.schedule.timezone == "Asia/Jakarta"

    detail = job.run(_next_wib_morning())

    assert "queued" in detail
    text = _queued(runtime.paths)[-1]
    assert "Daily summary" in text
    assert "Fills: 1" in text


def test_report_jobs_follow_notify_level(runtime: TradingRuntime) -> None:
    _write_config(runtime.paths, level="errors")
    config = TaosConfig.model_validate(
        {**runtime.config.model_dump(mode="json"), "gateway": {"telegram": {
            "allowed_user_ids": [OPERATOR], "notify_level": "errors"}}}
    )  # fmt: skip

    assert daily_report_job(runtime.paths, config) is None
    assert weekly_report_job(runtime.paths, config) is None


def test_weekly_report_job_queues_the_evaluation(runtime: TradingRuntime) -> None:
    _buy(runtime)
    job = weekly_report_job(runtime.paths, runtime.config)
    assert job is not None
    assert job.schedule.text == "0 8 * * 1"

    job.run(datetime.now(UTC) + timedelta(minutes=1))

    text = _queued(runtime.paths)[-1]
    assert text.startswith("📈 Weekly evaluation")
    assert len(text) <= 3400


# --- mode monitor ---------------------------------------------------------------------------


class Prices:
    def __init__(self, mid: str) -> None:
        self.mid = D(mid)

    def __call__(self, symbol: str) -> PriceQuote | None:
        now = datetime.now(UTC)
        spread = D("0.01")
        return PriceQuote(
            "binance", symbol, self.mid - spread, self.mid + spread, self.mid, now, now
        )


class Wakes:
    def __init__(self, *, consumed: bool = True) -> None:
        self.calls: list[tuple[str, str]] = []
        self.consumed = consumed

    def __call__(self, summary: str, prompt: str) -> tuple[bool, str]:
        self.calls.append((summary, prompt))
        return self.consumed, "agent woken" if self.consumed else "agent busy"


def _monitor(paths: ProfilePaths, prices: Prices, wakes: Wakes) -> MonitorJob:
    config = MonitorConfig(name="btc-watch", every="5m", symbols=("BTC/USDT",), move_pct=D(2))
    return MonitorJob(paths, config, prices, wakes)


def test_monitor_wakes_the_agent_only_past_the_threshold(runtime: TradingRuntime) -> None:
    prices, wakes = Prices("100"), Wakes()
    monitor = _monitor(runtime.paths, prices, wakes)
    now = datetime.now(UTC)

    assert monitor(now) == "baseline recorded"
    assert monitor(now) == "unchanged"  # hash sama: tanpa perbandingan lebih lanjut
    prices.mid = D("98.5")
    assert monitor(now) == "changed below threshold"
    assert wakes.calls == []

    prices.mid = D("97")  # -3% dari baseline 100
    assert monitor(now).startswith("threshold crossed")

    summary, prompt = wakes.calls[0]
    assert "BTC/USDT 100 → 97" in summary
    assert "-3.00%" in prompt
    assert "not typed by the operator" in prompt


def test_monitor_baseline_moves_after_a_wake(runtime: TradingRuntime) -> None:
    prices, wakes = Prices("100"), Wakes()
    monitor = _monitor(runtime.paths, prices, wakes)
    now = datetime.now(UTC)
    monitor(now)
    prices.mid = D("97")
    monitor(now)

    prices.mid = D("96")  # hanya -1% dari baseline baru (97)
    monitor(now)

    assert len(wakes.calls) == 1


def test_monitor_includes_open_positions_in_the_prompt(runtime: TradingRuntime) -> None:
    _buy(runtime)
    prices, wakes = Prices("100"), Wakes()
    monitor = _monitor(runtime.paths, prices, wakes)
    now = datetime.now(UTC)
    monitor(now)
    prices.mid = D("103")
    monitor(now)

    assert "Open positions: BTC/USDT 0.0999" in wakes.calls[0][1]  # fee paper dipotong dari koin


def test_monitor_state_survives_restart(runtime: TradingRuntime) -> None:
    prices, wakes = Prices("100"), Wakes()
    now = datetime.now(UTC)
    _monitor(runtime.paths, prices, wakes)(now)

    prices.mid = D("97")
    _monitor(runtime.paths, prices, wakes)(now)  # instance baru = daemon restart

    assert len(wakes.calls) == 1


def test_monitor_without_quotes_does_nothing(runtime: TradingRuntime) -> None:
    wakes = Wakes()
    config = MonitorConfig(name="btc-watch", symbols=("BTC/USDT",))
    monitor = MonitorJob(runtime.paths, config, lambda _s: None, wakes)

    assert monitor(datetime.now(UTC)) == "no fresh quotes"


def test_busy_agent_keeps_the_baseline_for_the_next_run(runtime: TradingRuntime) -> None:
    """Agent sibuk: pemicu tidak boleh hangus diam-diam (review #84, M1)."""
    prices, busy = Prices("100"), Wakes(consumed=False)
    now = datetime.now(UTC)
    _monitor(runtime.paths, prices, busy)(now)
    prices.mid = D("97")
    _monitor(runtime.paths, prices, busy)(now)

    free = Wakes()
    prices.mid = D("97.1")
    _monitor(runtime.paths, prices, free)(now)

    assert len(busy.calls) == 1
    assert len(free.calls) == 1
    assert "100 → 97.1" in free.calls[0][0]


def test_symbol_missing_a_quote_keeps_its_baseline(runtime: TradingRuntime) -> None:
    """Quote ETH hilang sesaat: ETH tetap dipantau dari baseline lamanya (review #84, M2)."""
    mids = {"BTC/USDT": D(100), "ETH/USDT": D(10)}

    def quote(symbol: str) -> PriceQuote | None:
        mid = mids.get(symbol)
        return None if mid is None else Prices(str(mid))(symbol)

    config = MonitorConfig(name="pair", symbols=("BTC/USDT", "ETH/USDT"), move_pct=D(2))
    wakes = Wakes()
    now = datetime.now(UTC)
    MonitorJob(runtime.paths, config, quote, wakes)(now)
    del mids["ETH/USDT"]
    mids["BTC/USDT"] = D("100.5")
    MonitorJob(runtime.paths, config, quote, wakes)(now)  # baseline: ETH tidak boleh hilang
    mids["ETH/USDT"] = D("9.5")
    MonitorJob(runtime.paths, config, quote, wakes)(now)

    assert len(wakes.calls) == 1
    assert "ETH/USDT 10 → 9.5" in wakes.calls[0][0]


def test_daily_report_is_caught_up_later_in_the_day(runtime: TradingRuntime) -> None:
    """Daemon mati 06:50-09:10 WIB: ringkasan tetap dikirim (review #84, H2)."""
    job = daily_report_job(runtime.paths, runtime.config)
    assert job is not None
    slot = _next_wib_morning()

    assert job.window(slot) >= timedelta(hours=12)


# --- A1: baris autopilot di laporan 07:00 -----------------------------------------------------


def _ap_store(paths: ProfilePaths, at: datetime) -> AutopilotStore:
    return AutopilotStore(paths.state_db, "demo", clock=lambda: at)


def test_daily_report_has_no_autopilot_line_when_it_never_ran(runtime: TradingRuntime) -> None:
    job = daily_report_job(runtime.paths, runtime.config)
    assert job is not None

    job.run(_next_wib_morning())

    assert "Autopilot" not in _queued(runtime.paths)[-1]


def test_daily_report_counts_autopilot_actions_of_the_last_24_hours(
    runtime: TradingRuntime,
) -> None:
    slot = _next_wib_morning()
    paths = runtime.paths
    _ap_store(paths, slot - timedelta(hours=30)).record(Decision("c0", "pause", "applied", "x"))
    recent = _ap_store(paths, slot - timedelta(hours=3))
    recent.set_state("on", "enabled in config.yaml")
    for action, verdict in (("activate", "applied"), ("backtest", "applied"),
                            ("tune", "rejected"), ("hold", "skipped"),
                            ("invalid_output", "rejected"), ("restart", "applied")):  # fmt: skip
        recent.record(Decision("c1", action, verdict))
    job = daily_report_job(paths, runtime.config)
    assert job is not None

    job.run(slot)

    line = next(x for x in _queued(paths)[-1].splitlines() if "Autopilot" in x)
    assert line == ("Autopilot: on · last 24 h: 2 applied, 1 rejected, 1 invalid model output,"
                    " 1 daemon restart")  # fmt: skip


def test_daily_report_shows_a_halted_autopilot_and_its_reason(runtime: TradingRuntime) -> None:
    slot = _next_wib_morning()
    _ap_store(runtime.paths, slot - timedelta(hours=2)).set_state("halted", "kill_switch: on")
    job = daily_report_job(runtime.paths, runtime.config)
    assert job is not None

    job.run(slot)

    text = _queued(runtime.paths)[-1]
    assert "Autopilot: halted (kill_switch: on) · last 24 h: no actions" in text
