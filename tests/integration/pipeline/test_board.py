"""Papan pipeline (B49, P15): DAG, kesiapan, lease, at-most-once, retry, pemutus sirkuit."""

import threading
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.pipeline.board import Board
from taos.pipeline.breaker import BreakerPolicy
from taos.pipeline.codec import CodecError
from taos.pipeline.dag import DagError
from taos.pipeline.model import TaskSpec
from taos.pipeline.queries import breakers, get_run, get_task, run_tasks
from tests.integration.pipeline.helpers import LEASE, Clock, fan_in

ALL = ("market_scan", "analyst_brief", "synthesis")


@pytest.fixture
def state_db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def board(state_db: Path, clock: Clock) -> Iterator[Board]:
    b = Board.open(
        state_db, clock=clock, policy=BreakerPolicy(3, timedelta(minutes=15), timedelta(minutes=10))
    )
    yield b
    b.close()


def _statuses(board: Board, run_id: str) -> dict[str, str]:
    return {t.key: t.status for t in run_tasks(board.connection, run_id)}


def _finish(board: Board, kind: str, result: dict[str, object] | None = None) -> str:
    claim = board.claim("w1", (kind,), lease=LEASE)
    assert claim is not None
    assert board.complete(claim, result or {"ok": True})
    return claim.key


# --- DAG -----------------------------------------------------------------------------------


def test_cycle_is_rejected_and_nothing_is_written(board: Board) -> None:
    specs = [
        TaskSpec("a", "market_scan", after=("c",)),
        TaskSpec("b", "market_scan", after=("a",)),
        TaskSpec("c", "market_scan", after=("b",)),
    ]
    with pytest.raises(DagError, match="cycle"):
        board.create_run("loop", specs, trigger="cli:1")

    assert board.connection.execute("SELECT COUNT(*) FROM pipeline_runs").fetchone()[0] == 0


@pytest.mark.parametrize(
    ("specs", "message"),
    [
        ([TaskSpec("a", "x", after=("a",))], "itself"),
        ([TaskSpec("a", "x", after=("zz",))], "unknown"),
        ([TaskSpec("a", "x"), TaskSpec("a", "x")], "unique"),
        ([TaskSpec("A!", "x")], "keys"),
        ([], "at least one"),
    ],
)
def test_invalid_graphs_are_rejected(board: Board, specs: list[TaskSpec], message: str) -> None:
    with pytest.raises(DagError, match=message):
        board.create_run("bad", specs, trigger="cli:1")


def test_float_payload_is_refused(board: Board) -> None:
    with pytest.raises(CodecError):
        board.create_run("f", [TaskSpec("a", "market_scan", {"price": 0.1})], trigger="cli:1")


def test_scheduled_creation_is_idempotent(board: Board) -> None:
    first = board.create_run("p", fan_in(), trigger="schedule:2026-11-11T08:00")

    assert first is not None
    assert board.create_run("p", fan_in(), trigger="schedule:2026-11-11T08:00") is None


# --- kesiapan ------------------------------------------------------------------------------


def test_readiness_propagates_through_the_dag(board: Board) -> None:
    run_id = board.create_run("p", fan_in(), trigger="cli:1")
    assert run_id is not None
    assert _statuses(board, run_id) == {
        "scan": "ready", "a1": "pending", "a2": "pending", "final": "pending",
    }  # fmt: skip

    _finish(board, "market_scan", {"top": ["BTC/USDT"], "change": Decimal("1.25")})
    assert _statuses(board, run_id)["a1"] == "ready"
    assert _statuses(board, run_id)["final"] == "pending"

    _finish(board, "analyst_brief")
    assert _statuses(board, run_id)["final"] == "pending"
    _finish(board, "analyst_brief")
    assert _statuses(board, run_id)["final"] == "ready"

    claim = board.claim("w1", ("synthesis",), lease=LEASE)
    assert claim is not None
    assert [d.key for d in claim.deps] == ["a1", "a2"]
    assert board.complete(claim, {"proposal": "hold"})
    run = get_run(board.connection, run_id)
    assert run is not None
    assert run.status == "done"


def test_dependency_results_keep_decimals(board: Board) -> None:
    board.create_run("p", fan_in(1), trigger="cli:1")
    _finish(board, "market_scan", {"change": Decimal("1.25")})

    claim = board.claim("w1", ("analyst_brief",), lease=LEASE)

    assert claim is not None
    # Decimal disimpan sebagai teks persis (tanpa float), dibaca kembali tanpa kehilangan presisi.
    assert claim.deps[0].result["change"] == "1.25"


def test_failed_dependency_blocks_strict_dependents(board: Board) -> None:
    run_id = board.create_run("p", fan_in(tolerate=False), trigger="cli:1")
    assert run_id is not None
    _finish(board, "market_scan")
    _finish(board, "analyst_brief")
    claim = board.claim("w1", ("analyst_brief",), lease=LEASE)
    assert claim is not None
    assert board.fail(claim, "boom", permanent=True) == "failed"

    assert _statuses(board, run_id)["final"] == "blocked"
    run = get_run(board.connection, run_id)
    assert run is not None
    assert run.status == "failed"


def test_tolerant_synthesis_runs_with_partial_results(board: Board) -> None:
    run_id = board.create_run("p", fan_in(), trigger="cli:1")
    assert run_id is not None
    _finish(board, "market_scan")
    _finish(board, "analyst_brief")
    claim = board.claim("w1", ("analyst_brief",), lease=LEASE)
    assert claim is not None
    board.fail(claim, "boom", permanent=True)

    assert _statuses(board, run_id)["final"] == "ready"


def test_scan_failure_blocks_everything_downstream(board: Board) -> None:
    run_id = board.create_run("p", fan_in(), trigger="cli:1")
    assert run_id is not None
    claim = board.claim("w1", ("market_scan",), lease=LEASE)
    assert claim is not None
    board.fail(claim, "no data", permanent=True)

    assert _statuses(board, run_id) == {
        "scan": "failed", "a1": "blocked", "a2": "blocked", "final": "blocked",
    }  # fmt: skip


# --- lease ---------------------------------------------------------------------------------


def test_expired_lease_returns_to_ready_and_stale_worker_loses(board: Board, clock: Clock) -> None:
    run_id = board.create_run("p", [TaskSpec("scan", "market_scan")], trigger="cli:1")
    assert run_id is not None
    stale = board.claim("w-old", ALL, lease=LEASE)
    assert stale is not None

    clock.advance(minutes=4)
    assert board.expire_leases() == 0
    clock.advance(minutes=2)
    assert board.expire_leases() == 1
    task = get_task(board.connection, stale.task_id)
    assert task is not None
    assert task.status == "ready"
    assert "lease expired" in task.error

    clock.advance(minutes=5)  # backoff retry
    fresh = board.claim("w-new", ALL, lease=LEASE)
    assert fresh is not None
    assert fresh.attempt == 2
    assert not board.complete(stale, {"from": "old"})
    assert board.complete(fresh, {"from": "new"})
    done = get_task(board.connection, stale.task_id)
    assert done is not None
    assert done.result == {"from": "new"}


def test_lease_expiry_on_last_attempt_fails(board: Board, clock: Clock) -> None:
    board.create_run("p", [TaskSpec("scan", "market_scan", max_attempts=1)], trigger="cli:1")
    claim = board.claim("w", ALL, lease=LEASE)
    assert claim is not None

    clock.advance(minutes=6)
    board.expire_leases()

    task = get_task(board.connection, claim.task_id)
    assert task is not None
    assert task.status == "failed"


# --- at-most-once --------------------------------------------------------------------------


def test_concurrent_claimers_complete_each_task_at_most_once(state_db: Path, clock: Clock) -> None:
    setup = Board.open(state_db, clock=clock)
    specs = [TaskSpec(f"t{i}", "market_scan") for i in range(30)]
    run_id = setup.create_run("p", specs, trigger="cli:1")
    assert run_id is not None
    wins: list[tuple[str, str]] = []
    lock = threading.Lock()
    barrier = threading.Barrier(6)

    def worker(name: str) -> None:
        board = Board.open(state_db, clock=clock)
        barrier.wait()
        try:
            while (claim := board.claim(name, ALL, lease=LEASE)) is not None:
                # Dua kali complete: hanya satu yang boleh tercatat.
                first = board.complete(claim, {"by": name})
                second = board.complete(claim, {"by": name, "again": True})
                assert not second
                if first:
                    with lock:
                        wins.append((claim.task_id, name))
        finally:
            board.close()

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    task_ids = [task_id for task_id, _ in wins]
    assert len(task_ids) == 30
    assert len(set(task_ids)) == 30
    rows = run_tasks(setup.connection, run_id)
    assert all(t.status == "done" and t.attempts == 1 for t in rows)
    assert all(t.result["by"] == dict(wins)[t.id] for t in rows)
    setup.close()


def test_cancelled_task_cannot_be_completed(board: Board) -> None:
    run_id = board.create_run("p", fan_in(), trigger="cli:1")
    assert run_id is not None
    claim = board.claim("w", ALL, lease=LEASE)
    assert claim is not None

    assert board.cancel(run_id) == 4
    assert not board.complete(claim, {"late": True})
    assert board.cancel(run_id) == 0  # idempoten
    run = get_run(board.connection, run_id)
    assert run is not None
    assert run.status == "cancelled"
    assert board.cancel("p-unknown") is None


# --- retry ---------------------------------------------------------------------------------


def test_retries_until_max_attempts_with_backoff(board: Board, clock: Clock) -> None:
    board.create_run("p", [TaskSpec("scan", "market_scan", max_attempts=2)], trigger="cli:1")
    claim = board.claim("w", ALL, lease=LEASE)
    assert claim is not None
    assert board.fail(claim, "timeout") == "ready"

    assert board.claim("w", ALL, lease=LEASE) is None  # backoff belum lewat
    clock.advance(seconds=31)
    again = board.claim("w", ALL, lease=LEASE)
    assert again is not None
    assert again.attempt == 2
    assert board.fail(again, "timeout") == "failed"
    assert board.claim("w", ALL, lease=LEASE) is None


def test_defer_does_not_count_an_attempt(board: Board, clock: Clock) -> None:
    board.create_run("p", [TaskSpec("s", "synthesis", max_attempts=1)], trigger="cli:1")
    claim = board.claim("w", ALL, lease=LEASE)
    assert claim is not None

    assert board.defer(claim, "LLM budget used up", timedelta(minutes=5))
    clock.advance(minutes=6)
    again = board.claim("w", ALL, lease=LEASE)

    assert again is not None
    assert again.attempt == 1
    assert breakers(board.connection) == []  # penundaan tidak menyentuh pemutus


# --- pemutus sirkuit -----------------------------------------------------------------------


def _fail_one(board: Board, kind: str = "market_scan") -> None:
    claim = board.claim("w", (kind,), lease=LEASE)
    assert claim is not None
    board.fail(claim, "venue down")  # kegagalan permanen tidak dihitung pemutus


def test_breaker_opens_half_opens_and_closes(board: Board, clock: Clock) -> None:
    board.create_run("p", [TaskSpec(f"t{i}", "market_scan") for i in range(6)], trigger="cli:1")
    for _ in range(3):
        _fail_one(board)

    (state,) = breakers(board.connection)
    assert state.state == "open"
    assert board.claim("w", ("market_scan",), lease=LEASE) is None  # open: tidak ada klaim

    clock.advance(minutes=11)
    probe = board.claim("w", ("market_scan",), lease=LEASE)
    assert probe is not None
    assert breakers(board.connection)[0].state == "half_open"
    assert board.claim("w", ("market_scan",), lease=LEASE) is None  # satu percobaan saja

    assert board.complete(probe, {})
    assert breakers(board.connection)[0].state == "closed"
    assert board.claim("w", ("market_scan",), lease=LEASE) is not None


def test_failed_probe_reopens_breaker(board: Board, clock: Clock) -> None:
    board.create_run("p", [TaskSpec(f"t{i}", "market_scan") for i in range(5)], trigger="cli:1")
    for _ in range(3):
        _fail_one(board)
    clock.advance(minutes=11)
    _fail_one(board)

    (state,) = breakers(board.connection)
    assert state.state == "open"
    assert state.opened_until == clock.now + timedelta(minutes=10)


def test_breaker_only_counts_failures_inside_the_window(board: Board, clock: Clock) -> None:
    board.create_run("p", [TaskSpec(f"t{i}", "market_scan") for i in range(4)], trigger="cli:1")
    _fail_one(board)
    _fail_one(board)
    clock.advance(minutes=16)
    _fail_one(board)

    assert breakers(board.connection)[0].state == "closed"


def test_breaker_is_per_kind(board: Board) -> None:
    board.create_run("p", [TaskSpec(f"t{i}", "market_scan") for i in range(3)], trigger="cli:1")
    board.create_run("q", [TaskSpec("s", "synthesis")], trigger="cli:1")
    for _ in range(3):
        _fail_one(board)

    assert board.claim("w", ALL, lease=LEASE) is not None  # synthesis tetap jalan
