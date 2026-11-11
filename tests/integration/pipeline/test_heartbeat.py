"""Heartbeat lease: tugas lama tidak diklaim ulang (tanpa biaya LLM ganda), tetap at-most-once."""

from collections.abc import Callable, Iterator, Mapping
from datetime import timedelta
from pathlib import Path

import pytest

from taos.pipeline.board import Board
from taos.pipeline.handlers import Handlers
from taos.pipeline.model import Claim, TaskSpec
from taos.pipeline.queries import get_task
from taos.pipeline.runner import BoardRunner
from tests.integration.pipeline.helpers import LEASE, Clock

MAX_AGE = timedelta(hours=24)
SCAN = ("market_scan",)


@pytest.fixture
def state_db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def board(state_db: Path, clock: Clock) -> Iterator[Board]:
    b = Board.open(state_db, clock=clock)
    yield b
    b.close()


def _claimed(board: Board) -> Claim:
    board.create_run("p", [TaskSpec("s", "market_scan")], trigger="cli:hb")
    claim = board.claim("w1", SCAN, lease=LEASE)
    assert claim is not None
    return claim


# --- Board.extend --------------------------------------------------------------------------


def test_extend_keeps_token_and_pushes_lease(board: Board, clock: Clock) -> None:
    claim = _claimed(board)
    clock.advance(minutes=4)

    assert board.extend(claim, LEASE, max_age=MAX_AGE)

    task = get_task(board.connection, claim.task_id)
    assert task is not None
    assert task.lease_until == clock.now + LEASE
    clock.advance(minutes=4)  # lewat lease awal (menit 5), belum lewat perpanjangan (menit 9)
    assert board.expire_leases() == 0
    assert board.claim("w2", SCAN, lease=LEASE) is None
    assert board.complete(claim, {"top": []})  # token yang sama tetap sah


def test_lost_lease_cannot_be_extended_or_completed(board: Board, clock: Clock) -> None:
    claim = _claimed(board)
    clock.advance(minutes=6)
    assert board.expire_leases() == 1
    clock.advance(minutes=1)  # lewati backoff retry
    fresh = board.claim("w2", SCAN, lease=LEASE)
    assert fresh is not None

    assert not board.extend(claim, LEASE, max_age=MAX_AGE)
    assert not board.complete(claim, {"top": ["stale"]})
    assert board.complete(fresh, {"top": ["fresh"]})
    task = get_task(board.connection, claim.task_id)
    assert task is not None
    assert task.result == {"top": ["fresh"]}


def test_expired_but_unswept_lease_is_not_revived(board: Board, clock: Clock) -> None:
    claim = _claimed(board)
    clock.advance(minutes=6)  # lease lewat; penyapu belum berjalan

    assert not board.extend(claim, LEASE, max_age=MAX_AGE)
    assert board.expire_leases() == 1


def test_extension_is_capped_by_max_run_age(board: Board, clock: Clock) -> None:
    claim = _claimed(board)
    cap = clock.now + timedelta(minutes=7)
    clock.advance(minutes=4)

    assert board.extend(claim, LEASE, max_age=timedelta(minutes=7))
    task = get_task(board.connection, claim.task_id)
    assert task is not None
    assert task.lease_until == cap
    clock.advance(minutes=3)
    assert not board.extend(claim, LEASE, max_age=timedelta(minutes=7))


def test_cancelled_task_cannot_be_extended(board: Board) -> None:
    claim = _claimed(board)
    board.cancel(claim.run_id)

    assert not board.extend(claim, LEASE, max_age=MAX_AGE)


# --- BoardRunner heartbeat -----------------------------------------------------------------


class _Slow:
    """Handler yang hanya mencatat jumlah panggilan (model LLM mahal)."""

    kind = "market_scan"
    uses_llm = False
    toolsets = ("market",)

    def __init__(self) -> None:
        self.calls = 0

    def run(self, claim: Claim) -> Mapping[str, object]:
        self.calls += 1
        return {"top": []}


class _Deferred:
    """`spawn` yang menahan target: tugas "sedang berjalan" sampai test menjalankannya."""

    def __init__(self) -> None:
        self.targets: list[Callable[[], None]] = []

    def __call__(self, target: Callable[[], None], _name: str) -> object:
        self.targets.append(target)
        return None


def _runner(state_db: Path, clock: Clock, spawn: _Deferred, handler: _Slow) -> BoardRunner:
    return BoardRunner(state_db, Handlers.of(handler), lease=LEASE, workers=2, clock=clock,
                       spawn=spawn, max_run_age=MAX_AGE)  # fmt: skip


def test_runner_heartbeat_prevents_duplicate_execution(
    board: Board, state_db: Path, clock: Clock
) -> None:
    board.create_run("p", [TaskSpec("s", "market_scan")], trigger="cli:hb")
    spawn, handler = _Deferred(), _Slow()
    runner = _runner(state_db, clock, spawn, handler)
    other = _runner(state_db, clock, _Deferred(), _Slow())
    try:
        assert runner.step() == 1
        for _ in range(12):  # 24 menit "berjalan", jauh melewati lease 5 menit
            clock.advance(minutes=2)
            runner.step()
            assert other.step() == 0
        spawn.targets[0]()
    finally:
        runner.close()
        other.close()

    task = get_task(board.connection, _only_task(board))
    assert task is not None
    assert (task.status, task.attempts) == ("done", 1)
    assert handler.calls == 1


def test_runner_without_heartbeat_would_lose_the_lease(
    board: Board, state_db: Path, clock: Clock
) -> None:
    """Kontrol: tanpa putaran runner (heartbeat berhenti), lease kedaluwarsa dan hasil dibuang."""
    board.create_run("p", [TaskSpec("s", "market_scan")], trigger="cli:hb")
    spawn = _Deferred()
    runner = _runner(state_db, clock, spawn, _Slow())
    try:
        assert runner.step() == 1
        clock.advance(minutes=6)
        assert board.expire_leases() == 1
        spawn.targets[0]()  # hasil terlambat: lease hilang, tidak dicatat
        task = get_task(board.connection, _only_task(board))
        assert task is not None
        assert task.status == "ready"
        assert task.result == {}
    finally:
        runner.close()


def test_runner_stops_beating_a_lost_lease(board: Board, state_db: Path, clock: Clock) -> None:
    board.create_run("p", [TaskSpec("s", "market_scan")], trigger="cli:hb")
    spawn = _Deferred()
    runner = _runner(state_db, clock, spawn, _Slow())
    try:
        assert runner.step() == 1
        claim_id = _only_task(board)
        board.cancel(board.connection.execute("SELECT run_id FROM pipeline_tasks").fetchone()[0])
        clock.advance(minutes=2)
        runner.step()
        assert runner.held == frozenset()
        task = get_task(board.connection, claim_id)
        assert task is not None
        assert task.status == "cancelled"
    finally:
        runner.close()


def _only_task(board: Board) -> str:
    (task_id,) = board.connection.execute("SELECT id FROM pipeline_tasks").fetchone()
    return str(task_id)
