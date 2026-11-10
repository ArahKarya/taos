"""E2E strategi di paper: sinyal -> intent -> risk -> order -> fill -> stop -> tutup (F2-8)."""

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.domain.types import Candle, PriceQuote
from taos.scheduler.ledger import RunLedger
from taos.skills.library import SignalOutcome
from taos.skills.loader import Strategy, parse_strategy
from taos.skills.runner import Candidate, Review, StrategyRunner
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal
EXAMPLE = Path(__file__).parents[3] / "src/taos/skills/examples/ema-trend-4h/SKILL.md"
BASE = [D(100)] * 120 + [D(100) - D(i + 1) / 100 for i in range(30)]
CROSS_UP = [*BASE, D("101.5")]
CROSS_DOWN = [*CROSS_UP, D(101), D(101), D(97)]  # EMA20 memotong ke bawah di candle terakhir


@dataclass
class ScriptedMarket:
    stack: Stack
    closes: list[Decimal] = field(default_factory=lambda: list(CROSS_UP))

    def quote(self, symbol: str) -> PriceQuote | None:
        return self.stack.market.quotes.get(symbol)

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        start = datetime(2026, 1, 1, tzinfo=UTC)
        rows = [
            Candle("paper", symbol, timeframe, start + timedelta(hours=4 * i), c, c + D("0.5"),
                   c - D("0.5"), c, D(10))
            for i, c in enumerate(self.closes)
        ]  # fmt: skip
        return rows[-limit:]


def example(**changes: object) -> Strategy:
    strategy = parse_strategy(EXAMPLE.read_text(encoding="utf-8"), EXAMPLE)
    return replace(strategy, spec=strategy.spec.model_copy(update=changes))


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _runner(
    stack: Stack, strategy: Strategy, market: ScriptedMarket, **kw: object
) -> StrategyRunner:
    return StrategyRunner(oms=stack.oms, market=market, venue="paper", strategies=(strategy,), **kw)  # type: ignore[arg-type]


def _run(runner: StrategyRunner, strategy: Strategy) -> list[object]:
    return runner.run_strategy(strategy, runner.strategy_ids[strategy.spec.name])  # type: ignore[return-value]


def test_script_strategy_full_lifecycle_is_linked_in_journal(stack: Stack) -> None:
    strategy = example()
    market = ScriptedMarket(stack)
    runner = _runner(stack, strategy, market)

    [entry] = _run(runner, strategy)
    assert entry.status == "submitted", entry  # type: ignore[attr-defined]
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty > 0
    assert position.stop_price is not None
    assert position.stop_price < D("100.01")
    # Ukuran dipotong ke max_order_pct 2% (dengan margin), bukan risiko 0.5% murni.
    assert position.qty * D("100.01") <= D(20)

    stack.set_price("90", "90.02")  # stop tersentuh
    stack.tick()

    assert stack.journal.position("paper", SYMBOL).qty == 0  # type: ignore[union-attr]
    chain = stack.conn.execute(
        "SELECT s.direction, i.origin, d.decision, o.role, o.status, f.qty IS NOT NULL"
        " FROM signals s JOIN order_intents i ON i.signal_id = s.id"
        " JOIN risk_decisions d ON d.intent_id = i.id JOIN orders o ON o.intent_id = i.id"
        " LEFT JOIN fills f ON f.order_id = o.id"
    ).fetchall()
    assert chain == [("long", "agent", "approved", "entry", "FILLED", 1)]
    stops = stack.conn.execute(
        "SELECT o.status, i.strategy_id IS NOT NULL FROM orders o"
        " JOIN order_intents i ON i.id = o.intent_id WHERE o.role = 'protective_stop'"
    ).fetchall()
    assert stops == [("FILLED", True)]


def test_same_candle_never_trades_twice(stack: Stack) -> None:
    strategy = example()
    runner = _runner(stack, strategy, ScriptedMarket(stack))

    _run(runner, strategy)
    stack.set_price("90", "90.02")
    stack.tick()  # posisi ditutup stop; candle yang sama masih menampilkan sinyal long
    [again] = _run(runner, strategy)

    assert again.status == "duplicate"  # type: ignore[attr-defined]
    assert stack.conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1


def test_cross_down_closes_own_position(stack: Stack) -> None:
    strategy = example()
    market = ScriptedMarket(stack)
    runner = _runner(stack, strategy, market)
    _run(runner, strategy)

    market.closes = list(CROSS_DOWN)
    [exit_step] = _run(runner, strategy)

    assert exit_step.status == "submitted", exit_step  # type: ignore[attr-defined]
    assert stack.journal.position("paper", SYMBOL).qty == 0  # type: ignore[union-attr]
    row = stack.conn.execute(
        "SELECT s.direction FROM order_intents i JOIN signals s ON s.id = i.signal_id"
        " JOIN orders o ON o.intent_id = i.id WHERE o.role = 'close'"
    ).fetchone()
    assert row == ("flat",)


def test_strategy_never_closes_someone_elses_position(stack: Stack) -> None:
    stack.buy("0.1")  # posisi operator/agent tanpa strategi
    strategy = example()
    market = ScriptedMarket(stack, list(CROSS_DOWN))
    runner = _runner(stack, strategy, market)

    [step] = _run(runner, strategy)

    assert step.status == "ignored"  # type: ignore[attr-defined]
    assert stack.journal.position("paper", SYMBOL).qty > 0  # type: ignore[union-attr]


def test_not_enough_data_and_no_signal(stack: Stack) -> None:
    strategy = example()
    market = ScriptedMarket(stack, [D(100)] * 10)
    runner = _runner(stack, strategy, market)

    assert _run(runner, strategy)[0].status == "no_data"  # type: ignore[attr-defined]
    market.closes = [D(100)] * 160
    assert _run(runner, strategy)[0].status == "no_signal"  # type: ignore[attr-defined]


def test_loosening_override_stops_startup(stack: Stack) -> None:
    with pytest.raises(ValueError, match="loosen"):
        _runner(stack, example(risk_overrides={"max_order_pct": D(50)}), ScriptedMarket(stack))


def test_tightened_override_caps_size(stack: Stack) -> None:
    strategy = example(risk_overrides={"max_order_pct": D("0.6")})
    runner = _runner(stack, strategy, ScriptedMarket(stack))

    [step] = _run(runner, strategy)

    assert step.status == "submitted", step  # type: ignore[attr-defined]
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty * D("100.01") <= D(6)  # 0.6% x 1000, bukan 2% profil


# --- llm_filter dan llm_full ---------------------------------------------------------------


def test_llm_filter_can_only_shrink_and_tighten(stack: Stack) -> None:
    seen: list[Candidate] = []

    def reviewer(candidate: Candidate) -> Review:
        seen.append(candidate)
        return Review(
            "approve", factor=D("0.5"), tighter_stop=candidate.stop + D("0.5"), reason="ok"
        )

    strategy = example(decision_mode="llm_filter")
    runner = _runner(stack, strategy, ScriptedMarket(stack), reviewer=reviewer)

    [step] = _run(runner, strategy)

    assert step.status == "submitted", step  # type: ignore[attr-defined]
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.stop_price == seen[0].stop + D("0.5")
    assert position.qty < seen[0].qty


@pytest.mark.parametrize(
    ("review", "expected"),
    [
        (Review("reject", reason="news risk"), "reviewer rejected"),
        (Review("approve", factor=D(2)), "factor"),
        (Review("approve", factor=D(0)), "factor"),
    ],
)
def test_llm_filter_rejections(stack: Stack, review: Review, expected: str) -> None:
    strategy = example(decision_mode="llm_filter")
    runner = _runner(stack, strategy, ScriptedMarket(stack), reviewer=lambda _c: review)

    [step] = _run(runner, strategy)

    assert step.status == "reviewed_out"  # type: ignore[attr-defined]
    assert expected in step.detail  # type: ignore[attr-defined]
    assert stack.journal.positions() == []


def test_llm_filter_cannot_loosen_stop_and_failure_rejects(stack: Stack) -> None:
    strategy = example(decision_mode="llm_filter")
    loosen = _runner(stack, strategy, ScriptedMarket(stack),
                     reviewer=lambda c: Review("approve", tighter_stop=c.stop - D(5)))  # fmt: skip
    [step] = _run(loosen, strategy)
    position = stack.journal.position("paper", SYMBOL)
    assert step.status == "submitted"  # type: ignore[attr-defined]
    assert position is not None
    assert position.stop_price is not None
    assert position.stop_price > D("100.01") - D(5)


def test_llm_filter_reviewer_error_is_rejection(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:

        def broken(_candidate: Candidate) -> Review:
            raise RuntimeError("model down")

        strategy = example(decision_mode="llm_filter")
        runner = _runner(stack, strategy, ScriptedMarket(stack), reviewer=broken)

        [step] = _run(runner, strategy)

        assert step.status == "reviewed_out"  # type: ignore[attr-defined]
        assert stack.journal.positions() == []
    finally:
        stack.conn.close()


def test_llm_full_delegates_with_signal(stack: Stack) -> None:
    calls: list[tuple[str, str, SignalOutcome, str]] = []

    def decider(strategy: Strategy, symbol: str, outcome: SignalOutcome, signal_id: str) -> str:
        calls.append((strategy.spec.name, symbol, outcome, signal_id))
        return "agent decided"

    strategy = example(decision_mode="llm_full")
    runner = _runner(stack, strategy, ScriptedMarket(stack), full_decider=decider)

    [step] = _run(runner, strategy)

    assert step.status == "delegated"  # type: ignore[attr-defined]
    assert calls[0][:2] == ("ema-trend-4h", SYMBOL)
    assert calls[0][3] == step.signal_id  # type: ignore[attr-defined]


@pytest.mark.parametrize("mode", ["llm_filter", "llm_full"])
def test_llm_modes_need_their_callback(stack: Stack, mode: str) -> None:
    with pytest.raises(ValueError, match="needs"):
        _runner(stack, example(decision_mode=mode), ScriptedMarket(stack))


def test_wrong_venue_refused(stack: Stack) -> None:
    with pytest.raises(ValueError, match="does not run on venue"):
        _runner(stack, example(venues=("binance-live",)), ScriptedMarket(stack))


# --- penjadwalan -----------------------------------------------------------------------------


def test_tick_runs_on_schedule_once_per_minute(stack: Stack) -> None:
    strategy = example()
    runner = _runner(stack, strategy, ScriptedMarket(stack))
    due = datetime(2026, 11, 2, 4, 5, 10, tzinfo=UTC)

    assert runner.tick(due - timedelta(minutes=1)) == []
    first = runner.tick(due)
    again = runner.tick(due + timedelta(seconds=30))

    assert [r.status for r in first] == ["submitted"]
    assert again == []


def test_symbol_error_is_contained(stack: Stack) -> None:
    class Broken(ScriptedMarket):
        def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
            raise RuntimeError("feed down")

    strategy = example()
    [step] = _run(_runner(stack, strategy, Broken(stack)), strategy)

    assert (step.status, step.detail) == ("error", "RuntimeError")  # type: ignore[attr-defined]


# --- review silang #48 -----------------------------------------------------------------------


def test_failed_exit_is_retried_on_next_run(stack: Stack) -> None:
    """Exit memakai keadaan: candle berikutnya masih 'EMA cepat di bawah' -> coba tutup lagi."""
    strategy = example()
    market = ScriptedMarket(stack)
    runner = _runner(stack, strategy, market)
    _run(runner, strategy)
    stack.market.quotes.clear()  # tidak ada harga: penutupan ditolak sementara

    market.closes = list(CROSS_DOWN)
    [failed] = _run(runner, strategy)
    assert failed.status == "rejected", failed  # type: ignore[attr-defined]
    assert stack.journal.position("paper", SYMBOL).qty > 0  # type: ignore[union-attr]

    # Candle berikutnya datang 4 jam kemudian: cooldown transien sudah lama lewat.
    stack.clock.advance(stack.config.risk.transient_cooldown_s + 1)
    stack.refresh()
    market.closes = [*CROSS_DOWN, D(96)]  # candle baru, tanpa persilangan baru
    [retried] = _run(runner, strategy)

    assert retried.status == "submitted", retried  # type: ignore[attr-defined]
    assert stack.journal.position("paper", SYMBOL).qty == 0  # type: ignore[union-attr]


def test_errored_schedule_is_retried_next_minute(stack: Stack) -> None:
    calls = {"n": 0}

    class Flaky(ScriptedMarket):
        def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("feed blip")
            return super().candles(symbol, timeframe, limit)

    strategy = example()
    runner = _runner(stack, strategy, Flaky(stack))
    due = datetime(2026, 11, 2, 4, 5, tzinfo=UTC)

    assert [r.status for r in runner.tick(due)] == ["error"]
    assert runner.tick(due + timedelta(seconds=20)) == []  # sekali per menit
    assert [r.status for r in runner.tick(due + timedelta(minutes=1))] == ["submitted"]
    assert runner.tick(due + timedelta(minutes=2)) == []  # sukses: tidak diulang


def test_slow_tick_catches_up_missed_schedule(stack: Stack) -> None:
    strategy = example()
    runner = _runner(stack, strategy, ScriptedMarket(stack))
    before = datetime(2026, 11, 2, 4, 3, tzinfo=UTC)

    assert runner.tick(before) == []
    # Tick berikutnya baru datang pukul 04:09 (mis. sesi LLM lama); jadwal 04:05 terlewat.
    assert [r.status for r in runner.tick(before + timedelta(minutes=6))] == ["submitted"]


def test_unfinished_candle_is_not_used_even_if_marked_closed(stack: Stack) -> None:
    strategy = example()
    market = ScriptedMarket(stack)
    runner = _runner(stack, strategy, market)
    last_open = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=4 * (len(CROSS_UP) - 1))

    early = runner.run_strategy(strategy, runner.strategy_ids["ema-trend-4h"],
                                now=last_open + timedelta(hours=4, seconds=5))  # fmt: skip
    late = runner.run_strategy(strategy, runner.strategy_ids["ema-trend-4h"],
                               now=last_open + timedelta(hours=4, minutes=5))  # fmt: skip

    assert early[0].status == "no_signal"  # candle persilangan belum lewat margin tutup
    assert late[0].status == "submitted"


def test_version_bump_does_not_retrade_candle(stack: Stack) -> None:
    v1 = example()
    runner = _runner(stack, v1, ScriptedMarket(stack))
    _run(runner, v1)
    stack.set_price("90", "90.02")
    stack.tick()
    stack.set_price("99.99", "100.01")

    v2 = example(version="1.1.0")
    runner2 = _runner(stack, v2, ScriptedMarket(stack))
    [step] = _run(runner2, v2)

    assert step.status == "duplicate"  # type: ignore[attr-defined]


def test_journal_writes_wait_for_the_oms_lock(stack: Stack) -> None:
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415

    strategy = example()
    runner = _runner(stack, strategy, ScriptedMarket(stack))
    held = threading.Event()

    def guardian_like() -> None:
        with stack.oms.lock:
            held.set()
            time.sleep(0.3)

    thread = threading.Thread(target=guardian_like)
    thread.start()
    held.wait()
    started = time.monotonic()
    _run(runner, strategy)
    thread.join()

    assert time.monotonic() - started >= 0.25  # menunggu, bukan menulis bersamaan


# --- ledger scheduler (#71, FR-SCH-02/05) ----------------------------------------------------


def _ledger(tmp_path: Path) -> RunLedger:
    return RunLedger.open(tmp_path / "state.db")


def test_restart_in_the_same_minute_does_not_rerun(stack: Stack, tmp_path: Path) -> None:
    strategy = example()
    due = datetime(2026, 11, 2, 4, 5, 10, tzinfo=UTC)
    ledger = _ledger(tmp_path)
    first = _runner(stack, strategy, ScriptedMarket(stack), ledger=ledger)
    assert [r.status for r in first.tick(due)] == ["submitted"]

    restarted = _runner(stack, strategy, ScriptedMarket(stack), ledger=ledger)

    assert restarted.tick(due + timedelta(seconds=20)) == []
    [run] = ledger.recent(job="strategy:ema-trend-4h")
    assert (run.slot, run.status) == (due.replace(second=0), "ok")


def test_slot_missed_while_stopped_runs_once_on_startup(stack: Stack, tmp_path: Path) -> None:
    """Jadwal 04:05, daemon hidup 04:50: masih dalam setengah periode (maks 2 jam)."""
    strategy = example()
    ledger = _ledger(tmp_path)
    previous = datetime(2026, 11, 2, 0, 5, tzinfo=UTC)  # slot sebelumnya dijalankan daemon
    ledger.claim("strategy:ema-trend-4h", previous)
    ledger.finish("strategy:ema-trend-4h", previous, "ok", "")
    runner = _runner(stack, strategy, ScriptedMarket(stack), ledger=ledger)
    start = datetime(2026, 11, 2, 4, 50, tzinfo=UTC)

    assert [r.status for r in runner.tick(start)] == ["submitted"]
    assert runner.tick(start + timedelta(minutes=1)) == []


def test_slot_missed_beyond_the_window_is_not_run(stack: Stack, tmp_path: Path) -> None:
    strategy = example()
    runner = _runner(stack, strategy, ScriptedMarket(stack), ledger=_ledger(tmp_path))

    assert runner.tick(datetime(2026, 11, 2, 7, 6, tzinfo=UTC)) == []  # 04:05 + 3 jam


def test_errored_slot_is_retried_through_the_ledger(stack: Stack, tmp_path: Path) -> None:
    calls = {"n": 0}

    class Flaky(ScriptedMarket):
        def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("feed blip")
            return super().candles(symbol, timeframe, limit)

    strategy = example()
    ledger = _ledger(tmp_path)
    runner = _runner(stack, strategy, Flaky(stack), ledger=ledger)
    due = datetime(2026, 11, 2, 4, 5, tzinfo=UTC)

    runner.tick(due)
    assert [r.status for r in runner.tick(due + timedelta(minutes=1))] == ["submitted"]
    [run] = ledger.recent(job="strategy:ema-trend-4h")
    assert (run.status, run.attempts) == ("ok", 2)


def test_cold_start_does_not_catch_up(stack: Stack, tmp_path: Path) -> None:
    """Strategi baru / deploy pertama: tanpa riwayat ledger, slot 04:05 bukan 'terlewat' (H3)."""
    strategy = example()
    runner = _runner(stack, strategy, ScriptedMarket(stack), ledger=_ledger(tmp_path))

    assert runner.tick(datetime(2026, 11, 2, 4, 50, tzinfo=UTC)) == []


def test_broken_ledger_does_not_stop_the_strategy(stack: Stack) -> None:
    """state.db terkunci: strategi tetap jalan (exit tidak boleh terlewat), review #84 H1."""
    import sqlite3  # noqa: PLC0415

    class Broken:
        def claim(self, job: str, slot: datetime, *, retry_errors: bool = False) -> bool:
            raise sqlite3.OperationalError("database is locked")

        def last_slot(self, job: str) -> datetime | None:
            raise sqlite3.OperationalError("database is locked")

        def finish(self, job: str, slot: datetime, status: str, detail: str) -> None:
            raise sqlite3.OperationalError("database is locked")

    strategy = example()
    runner = _runner(stack, strategy, ScriptedMarket(stack), ledger=Broken())

    results = runner.tick(datetime(2026, 11, 2, 4, 5, tzinfo=UTC))

    assert [r.status for r in results] == ["submitted"]


def test_reactivated_strategy_does_not_catch_up(stack: Stack, tmp_path: Path) -> None:
    """Run terakhir seminggu lalu: slot 04:05 bukan 'terlewat karena daemon mati'."""
    strategy = example()
    ledger = _ledger(tmp_path)
    week_ago = datetime(2026, 10, 26, 4, 5, tzinfo=UTC)
    ledger.claim("strategy:ema-trend-4h", week_ago)
    ledger.finish("strategy:ema-trend-4h", week_ago, "ok", "")
    runner = _runner(stack, strategy, ScriptedMarket(stack), ledger=ledger)

    assert runner.tick(datetime(2026, 11, 2, 4, 12, tzinfo=UTC)) == []


def test_watch_strategy_only_exits(stack: Stack) -> None:
    """B28: kurator menaruh strategi di watch -> tidak membuka posisi baru, tetap boleh keluar."""
    market = ScriptedMarket(stack)
    active = example(status="active")
    _run(_runner(stack, active, market), active)  # posisi dibuka saat masih active
    watched = example(status="watch")

    market.closes = list(CROSS_DOWN)
    [exit_step] = _run(_runner(stack, watched, market), watched)

    assert exit_step.status == "submitted", exit_step  # type: ignore[attr-defined]


def test_watch_strategy_ignores_a_fresh_entry_signal(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        watched = example(status="watch")
        [step] = _run(_runner(stack, watched, ScriptedMarket(stack)), watched)  # CROSS_UP

        assert (step.status, step.detail) == ("ignored", "watch: exits only")  # type: ignore[attr-defined]
        assert stack.journal.position("paper", SYMBOL) is None
    finally:
        stack.conn.close()
