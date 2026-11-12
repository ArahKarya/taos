"""Papan di shadow/live (B57): pekerja yang macet atau crash tidak pernah menahan guardian,
kill switch, RPC, maupun shutdown `taos run`."""

import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path

import pytest

from taos.board_scope import live_board_build
from taos.config.profile import ProfilePaths, profile_paths
from taos.llm.types import LlmResult, Message, ToolSpec
from taos.operator import kill
from taos.pipeline.board import Board
from taos.pipeline.handlers import Handlers
from taos.pipeline.jobs import enqueue_pipeline
from taos.pipeline.model import Claim, TaskSpec
from taos.pipeline.runner import BoardRunner
from taos.run import RunOptions, run_profile
from taos.runtime import TradingRuntime
from tests.integration.pipeline.live_helpers import (
    PROFILE,
    Source,
    live_profile,
    live_runtime,
)
from tests.integration.venues.fake_binance import FakeBinance

WAIT_S = 15


class _Hang:
    """Model yang tidak pernah menjawab sampai test melepasnya."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def complete(self, *, system: str, messages: tuple[Message, ...],
                 tools: tuple[ToolSpec, ...] = (), model: str | None = None,
                 max_tokens: int | None = None) -> LlmResult:  # fmt: skip
        self.entered.set()
        self.release.wait(60)
        raise RuntimeError("released")


class _Crash:
    def __init__(self) -> None:
        self.calls = 0

    def complete(self, *, system: str, messages: tuple[Message, ...],
                 tools: tuple[ToolSpec, ...] = (), model: str | None = None,
                 max_tokens: int | None = None) -> LlmResult:  # fmt: skip
        self.calls += 1
        raise RuntimeError("provider blew up")


def _wait(predicate: Callable[[], bool], timeout: float = WAIT_S) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def started() -> Iterator[TradingRuntime]:
    live_profile("shadow")
    runtime = live_runtime(FakeBinance(usdt="10000"))
    runtime.start()
    try:
        yield runtime
    finally:
        runtime.close()


def _board(runtime: TradingRuntime, stack: ExitStack, model: object) -> BoardRunner:
    build = live_board_build(runtime.paths, runtime.config, runtime, stack, model=model)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
    runner = build()
    runner.start()
    return runner


def test_hanging_board_worker_never_blocks_guardian_kill_or_shutdown(
    started: TradingRuntime,
) -> None:
    model = _Hang()
    stack = ExitStack()
    try:
        runner = _board(started, stack, model)
        enqueue_pipeline(started.paths, "scan-brief", "test:hang")
        assert model.entered.wait(WAIT_S), "analyst never reached the model"

        before = started.guardian.last_tick()
        assert _wait(lambda: started.guardian.last_tick() != before), "guardian stalled"
        assert kill(PROFILE).via_daemon is False  # dicatat di DB walau tanpa daemon
        assert _wait(lambda: runner.pause_reason() is not None), "board ignored the kill switch"

        began = time.monotonic()
        runner.close(timeout_s=1)
        assert time.monotonic() - began < 3  # shutdown tidak menunggu pekerja yang macet
    finally:
        model.release.set()
        stack.close()


def test_crashing_board_worker_fails_its_task_and_trading_loops_keep_running(
    started: TradingRuntime,
) -> None:
    model = _Crash()
    with ExitStack() as stack:
        runner = _board(started, stack, model)
        enqueue_pipeline(started.paths, "scan-brief", "test:crash")
        assert _wait(lambda: model.calls > 0), "analyst never reached the model"
        before = started.guardian.last_tick()

        assert _wait(lambda: started.guardian.last_tick() != before)
        assert runner.alive()
        assert started.syncer.alive()
        assert started.reconciler.alive()
        stack.callback(runner.close)


@pytest.mark.parametrize("workers", [1, 3])
def test_close_is_bounded_by_one_deadline_for_all_hung_workers(workers: int) -> None:
    live_profile("shadow")
    release = threading.Event()
    hung = _HangHandler(release)
    paths_state = _state_db()
    runner = BoardRunner(paths_state, Handlers.of(hung), lease=timedelta(minutes=5),
                         workers=workers)  # fmt: skip
    _queue(paths_state, workers)
    try:
        assert runner.step() == workers
        assert _wait(lambda: hung.running == workers)

        began = time.monotonic()
        runner.close(timeout_s=0.5)
        assert time.monotonic() - began < 1.0  # satu tenggat bersama, bukan 0.5 s per pekerja
    finally:
        release.set()


@pytest.fixture
def short_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # Path socket Unix dibatasi ~104 byte (macOS): TAOS_HOME pendek agar RPC daemon hidup.
    home = Path(tempfile.mkdtemp(prefix="t", dir="/tmp"))
    monkeypatch.setenv("TAOS_HOME", str(home))
    yield home
    shutil.rmtree(home, ignore_errors=True)


@pytest.mark.usefixtures("short_home")
def test_taos_run_shadow_with_a_hung_board_still_answers_kill_and_stops() -> None:
    live_profile("shadow")
    model = _Hang()
    output: list[str] = []
    stop = threading.Event()
    codes: list[int] = []
    thread = threading.Thread(target=lambda: codes.append(run_profile(
        RunOptions(PROFILE, tick_interval_s=0.01), write=output.append, stop=stop,
        market_source=Source(), model=model,  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
        client_factory=lambda _c, _s: FakeBinance(usdt="10000"),
    )))  # fmt: skip
    thread.start()
    try:
        assert _wait(lambda: any("Ctrl-C" in line for line in output)), output
        assert any(line.startswith("Pipeline board on") for line in output), output
        enqueue_pipeline(_paths(), "scan-brief", "test:e2e-hang")
        assert model.entered.wait(WAIT_S), output

        assert kill(PROFILE).via_daemon is True  # RPC daemon tetap menjawab
        stop.set()
        thread.join(WAIT_S)
        assert not thread.is_alive(), "shutdown waited for the hung board worker"
        assert codes == [0], output
    finally:
        model.release.set()
        stop.set()
        thread.join(WAIT_S)


# --- alat bantu ------------------------------------------------------------------------------


class _HangHandler:
    kind = "market_scan"
    uses_llm = False
    toolsets = ("market",)

    def __init__(self, release: threading.Event) -> None:
        self.release = release
        self.running = 0
        self._lock = threading.Lock()

    def run(self, claim: Claim) -> Mapping[str, object]:
        with self._lock:
            self.running += 1
        self.release.wait(60)
        return {}


def _paths() -> ProfilePaths:
    return profile_paths(PROFILE)


def _state_db() -> Path:
    return _paths().state_db


def _queue(state_db: Path, count: int) -> None:
    board = Board.open(state_db)
    try:
        for i in range(count):
            board.create_run(f"hang{i}", [TaskSpec("scan", "market_scan", {})], trigger=f"t{i}")
    finally:
        board.close()
