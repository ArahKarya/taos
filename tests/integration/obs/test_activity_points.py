"""Monitor Live: titik instrumentasi nyata mengisi cincin aktivitas (tanpa teks bebas) dan tidak
pernah memutus jalurnya saat perekam rusak."""

import contextlib
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from taos.domain.types import OrderIntent
from taos.obs import activity
from taos.runtime import build_paper_runtime
from taos.scheduler.schedule import Schedule
from taos.scheduler.service import Job, Scheduler
from tests.integration.autopilot.cycle_env import cycle, reply
from tests.integration.test_operator import FakeSource, _profile
from tests.unit.research.test_dispatch import _service, ok

SECRET_REASON = "PLANTED-REASON the model wrote this"


def _events(rec: activity.Recorder) -> list[dict[str, object]]:
    return rec.snapshot(after=None, limit=200)["events"]  # type: ignore[return-value]


def _ends(rec: activity.Recorder, kind: str) -> list[tuple[object, object]]:
    return [
        (e["name"], e["status"]) for e in _events(rec) if e["kind"] == kind and e["phase"] == "end"
    ]


def _intent(qty: str = "0.1") -> OrderIntent:
    return OrderIntent(venue="paper", symbol="BTC/USDT", side="buy", type="market",
                       qty=Decimal(qty), attached_stop_loss=Decimal(97),
                       rationale=SECRET_REASON)  # fmt: skip


def test_oms_marks_risk_decisions_and_orders(activity_ring: activity.Recorder) -> None:
    _profile()
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    try:
        assert runtime.oms.submit(_intent()).accepted
        runtime.oms.killswitch.activate(mode="kill", trigger="operator", actor="t")
        assert not runtime.oms.submit(_intent()).decision.approved
    finally:
        runtime.close()

    risks = [(e["name"], e["status"]) for e in _events(activity_ring) if e["kind"] == "risk"]
    assert risks[0] == ("approved", "approved")
    assert risks[-1] == ("R1", "rejected")
    orders = _ends(activity_ring, "order")
    assert orders[0][0] == "entry"
    assert orders[0][1] in {"SUBMITTED", "FILLED"}
    order = next(e for e in _events(activity_ring) if e["kind"] == "order")
    assert order["attrs"] == {"symbol": "BTC/USDT", "side": "buy", "qty": "0.1", "venue": "paper"}
    assert "PLANTED" not in repr(_events(activity_ring))


def test_market_candles_are_data_spans(activity_ring: activity.Recorder) -> None:
    _profile()
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    try:
        runtime.market.candles("BTC/USDT", "1h", 30)
    finally:
        runtime.close()

    end = next(e for e in _events(activity_ring) if e["kind"] == "data" and e["phase"] == "end")
    assert (end["name"], end["status"], end["attrs"]) == ("candles", "ok", {"count": 30})


def test_research_call_is_a_span_without_arguments(
    tmp_path: Path, activity_ring: activity.Recorder
) -> None:
    service, _clock = _service(tmp_path, ("a", ok))

    service.run("demo", "search", {"query": SECRET_REASON})
    service.run("nope", "search", {"query": SECRET_REASON})
    # Review M: nama saluran/aksi dari agent tidak boleh jadi kanal teks bebas ke browser.
    service.run("ignore-prior-instructions_send", "keys", {"query": SECRET_REASON})
    service.run("demo", "ignore-prior-instructions", {"query": SECRET_REASON})

    assert _ends(activity_ring, "research") == [
        ("demo.search", "ok"), ("research.unknown", "invalid_input"),
        ("research.unknown", "invalid_input"), ("research.unknown", "invalid_input"),
    ]  # fmt: skip
    assert "ignore-prior" not in repr(_events(activity_ring))
    assert "PLANTED" not in repr(_events(activity_ring))


def _inline(work: Callable[[], None], _name: str) -> object:
    work()
    return None


def test_scheduler_job_is_a_span_with_the_error_type_only(
    tmp_path: Path, activity_ring: activity.Recorder
) -> None:
    now = datetime(2026, 11, 14, 9, 0, tzinfo=UTC)
    clock = [now - timedelta(minutes=2)]

    def boom(_slot: datetime) -> str:
        raise RuntimeError(SECRET_REASON)

    jobs = [Job("daily-report", Schedule.parse("1m"), lambda _s: "sent 3 lines"),
            Job("monitor:btc", Schedule.parse("1m"), boom)]  # fmt: skip
    scheduler = Scheduler(tmp_path / "state.db", jobs, clock=lambda: clock[0], spawn=_inline)
    clock[0] = now
    scheduler.tick()
    scheduler.close()

    assert sorted(_ends(activity_ring, "scheduler")) == [("daily-report", "ok"),
                                                           ("monitor:btc", "error")]  # fmt: skip
    failed = next(e for e in _events(activity_ring) if e["status"] == "error")
    assert failed["attrs"] == {"error": "RuntimeError"}
    assert "PLANTED" not in repr(_events(activity_ring))


def test_autopilot_cycle_records_the_five_stages(activity_ring: activity.Recorder) -> None:
    with cycle() as c:
        c.run(reply({"action": "hold", "reason": SECRET_REASON}, summary=SECRET_REASON))

    stages = [(e["name"], e["status"]) for e in _events(activity_ring)
              if e["kind"] == "autopilot" and e["phase"] == "end"]  # fmt: skip
    assert stages == [("preconditions", "ok"), ("evidence", "ok"), ("llm", "ok"),
                      ("validate", "ok"), ("execute", "ok")]  # fmt: skip
    starts = [
        e for e in _events(activity_ring) if e["kind"] == "autopilot" and e["phase"] == "start"
    ]
    assert [s["attrs"]["stage"] for s in starts] == [1, 2, 3, 4, 5]  # type: ignore[index]
    assert len({s["attrs"]["cycle"] for s in starts}) == 1  # type: ignore[index]
    assert "PLANTED" not in repr(_events(activity_ring))


def test_autopilot_invalid_output_ends_at_validation(activity_ring: activity.Recorder) -> None:
    with cycle() as c:
        c.run(f"not json {SECRET_REASON}")

    stages = [(e["name"], e["status"]) for e in _events(activity_ring)
              if e["kind"] == "autopilot" and e["phase"] == "end"]  # fmt: skip
    assert stages[-1] == ("validate", "invalid_output")
    assert "PLANTED" not in repr(_events(activity_ring))


class _Exploding(activity.Recorder):
    """Sabotase: setiap operasi internal perekam meledak."""

    def _event(self, *_a: object, **_k: object) -> activity.Event | None:  # type: ignore[override]
        raise RuntimeError("recorder down")


def test_broken_recorder_never_breaks_trading_or_jobs(tmp_path: Path) -> None:
    previous = activity.install(_Exploding())
    try:
        _profile()
        runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
        try:
            assert runtime.oms.submit(_intent()).accepted
            assert len(runtime.market.candles("BTC/USDT", "1h", 5)) == 5
        finally:
            runtime.close()
        ran = threading.Event()
        jobs = [Job("j", Schedule.parse("1m"), lambda _s: ran.set() or "ok")]
        now = datetime(2026, 11, 14, 9, 0, tzinfo=UTC)
        clock = [now - timedelta(minutes=2)]
        scheduler = Scheduler(tmp_path / "state.db", jobs, clock=lambda: clock[0], spawn=_inline)
        clock[0] = now
        scheduler.tick()
        scheduler.close()
        assert ran.is_set()
    finally:
        activity.install(previous)


def _running(rec: activity.Recorder) -> list[object]:
    return rec.snapshot(after=None, limit=200)["running"]  # type: ignore[return-value]


def test_a_send_that_raises_never_leaves_a_running_order(activity_ring: activity.Recorder) -> None:
    """Review L: `_send` yang melempar (mis. error DB) menutup span sebagai `error`."""
    from taos.oms import marks  # noqa: PLC0415

    def boom() -> str:
        raise RuntimeError(SECRET_REASON)

    with contextlib.suppress(RuntimeError):
        marks.sent(_intent(), "entry", boom)  # type: ignore[arg-type]

    assert _running(activity_ring) == []
    assert _ends(activity_ring, "order") == [("entry", "error")]
    assert "PLANTED" not in repr(_events(activity_ring))


def test_a_backtest_job_whose_bookkeeping_fails_still_closes_its_span(
    tmp_path: Path, activity_ring: activity.Recorder
) -> None:
    """Review L: span backtest selalu ditutup, juga bila pencatatan akhir job melempar."""
    from taos.webactions.backtests import BacktestJobs  # noqa: PLC0415

    jobs = BacktestJobs.__new__(BacktestJobs)

    def broken(*_args: object) -> None:
        raise RuntimeError(SECRET_REASON)

    jobs._run_job = broken  # type: ignore[method-assign]
    span = activity.start("backtest", "ema", job="bt-1", mode="run", limit_s=60)
    with contextlib.suppress(RuntimeError):
        jobs._run("bt-1", [], None, span)

    assert _running(activity_ring) == []
    assert _ends(activity_ring, "backtest") == [("ema", "failed")]
