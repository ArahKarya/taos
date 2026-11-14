"""B58 review: bacaan dashboard tidak boleh menekan daemon trading (slot RPC, lock cache)."""

import shutil
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from taos.config.profile import ProfilePaths, init_profile
from taos.dashboard.daemon import DaemonReader, DaemonReadError
from taos.marketdata.cache import MarketCache
from taos.rpc.client import DaemonUnavailableError, RemoteError, call
from taos.rpc.handlers import daemon_handlers
from taos.rpc.server import MAX_READ_HANDLERS, RpcServer, socket_path
from taos.runtime import build_paper_runtime
from tests.integration.test_operator import FakeSource


@pytest.fixture(autouse=True)
def _short_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = Path(tempfile.mkdtemp(prefix="t", dir="/tmp"))
    monkeypatch.setenv("TAOS_HOME", str(home))
    yield home
    shutil.rmtree(home, ignore_errors=True)


def _profile() -> ProfilePaths:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    return paths


def test_read_handlers_are_capped_and_control_methods_still_answer() -> None:
    paths = _profile()
    release = threading.Event()

    def slow(_params: dict[str, object]) -> object:
        release.wait(10)
        return {"candles": []}

    handlers = {"candles": slow, "market": slow, "kill": lambda _p: {"mode": "kill"}}
    server = RpcServer(socket_path(paths), handlers)
    server.start()
    results: list[str] = []

    def reader() -> None:
        try:
            call(socket_path(paths), "candles", {}, timeout_s=10)
            results.append("ok")
        except RemoteError as exc:
            results.append(str(exc))

    threads = [threading.Thread(target=reader) for _ in range(MAX_READ_HANDLERS + 2)]
    try:
        for thread in threads:
            thread.start()
        time.sleep(0.5)
        start = time.monotonic()
        killed = call(socket_path(paths), "kill", {}, timeout_s=3)
        kill_elapsed = time.monotonic() - start
    finally:
        release.set()
        for thread in threads:
            thread.join(10)
        server.stop()

    assert killed == {"mode": "kill"}
    assert kill_elapsed < 1
    assert results.count("ok") == MAX_READ_HANDLERS
    assert sum("busy" in r for r in results) == 2


def test_blocked_cache_lock_fails_fast_and_kill_still_answers() -> None:
    paths = _profile()
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    runtime.cache = MarketCache.in_memory()
    server = RpcServer(socket_path(paths), daemon_handlers(runtime))
    server.start()
    lock: Any = runtime.cache._lock  # pyright: ignore[reportPrivateUsage]
    lock.acquire()  # penulis cache "macet"
    try:
        start = time.monotonic()
        with pytest.raises(RemoteError, match="busy"):
            call(socket_path(paths), "candles", {"symbol": "BTC/USDT", "timeframe": "1h"})
        elapsed = time.monotonic() - start
        status = call(socket_path(paths), "status")
    finally:
        lock.release()
        server.stop()
        runtime.close()

    assert elapsed < 3
    assert status["via_daemon"] is True


def test_reader_backs_off_after_a_failure() -> None:
    paths = _profile()
    calls: list[str] = []
    now = [100.0]

    def failing(*_a: object, **_k: object) -> dict[str, Any]:
        calls.append("x")
        raise DaemonUnavailableError("daemon did not answer: TimeoutError")

    reader = DaemonReader(caller=failing, clock=lambda: now[0])
    for _ in range(3):
        with pytest.raises(DaemonReadError):
            reader.read(paths, "market")
    assert calls == ["x"]  # 15 s tidak ditanya lagi
    now[0] += 16
    with pytest.raises(DaemonReadError):
        reader.read(paths, "market")
    assert calls == ["x", "x"]


def test_slow_regime_reads_have_their_own_single_slot_and_spare_the_live_reads() -> None:
    paths = _profile()
    release = threading.Event()
    entered = threading.Event()

    def slow_regime(_params: dict[str, object]) -> object:
        entered.set()
        release.wait(10)
        return {"symbols": []}

    handlers = {
        "regime": slow_regime,
        "market": lambda _p: {"quotes": []},
        "candles": lambda _p: {"candles": []},
        "kill": lambda _p: {"mode": "kill"},
    }
    server = RpcServer(socket_path(paths), handlers)
    server.start()
    outcomes: list[str] = []

    def regime() -> None:
        try:
            call(socket_path(paths), "regime", {}, timeout_s=10)
            outcomes.append("ok")
        except RemoteError as exc:
            outcomes.append(str(exc))

    first = threading.Thread(target=regime)
    try:
        first.start()
        assert entered.wait(5)
        regime()  # regime kedua saat yang pertama berjalan: ditolak cepat
        assert any("busy" in o for o in outcomes)
        # bacaan hidup memakai slot sendiri: tetap terlayani
        for method in ("market", "candles"):
            assert call(socket_path(paths), method, {}, timeout_s=3)
        assert call(socket_path(paths), "kill", {}, timeout_s=3) == {"mode": "kill"}
    finally:
        release.set()
        first.join(10)
        server.stop()
    assert outcomes.count("ok") == 1
