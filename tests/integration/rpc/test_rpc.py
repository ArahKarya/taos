"""F4-1 (#67): RPC daemon lewat Unix socket."""

import json
import os
import shutil
import socket
import stat
import tempfile
import threading
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from taos import operator
from taos.cli import app
from taos.config.profile import ProfilePaths, init_profile
from taos.domain.types import OrderIntent
from taos.rpc.client import DaemonUnavailableError, RemoteError, call
from taos.rpc.handlers import METHODS, daemon_handlers
from taos.rpc.server import RpcServer, socket_path
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.test_operator import FakeSource

D = Decimal
SYMBOL = "BTC/USDT"
runner = CliRunner()


@pytest.fixture(autouse=True)
def _short_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # Path socket Unix dibatasi ~104 byte (macOS): TAOS_HOME pendek khusus test RPC.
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


@pytest.fixture
def daemon() -> Iterator[tuple[ProfilePaths, TradingRuntime, RpcServer]]:
    paths = _profile()
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    server = RpcServer(socket_path(paths), daemon_handlers(runtime))
    server.start()
    yield paths, runtime, server
    server.stop()
    runtime.close()


def _open(runtime: TradingRuntime) -> None:
    intent = OrderIntent(
        venue="paper", symbol=SYMBOL, side="buy", type="market", qty=D("0.1"),
        attached_stop_loss=D(97),
    )  # fmt: skip
    assert runtime.oms.submit(intent).accepted


def _resting(runtime: TradingRuntime) -> None:
    intent = OrderIntent(
        venue="paper", symbol=SYMBOL, side="buy", type="limit", qty=D("0.1"),
        limit_price=D("99.50"), attached_stop_loss=D(97),
    )  # fmt: skip
    assert runtime.oms.submit(intent).accepted


# --- protokol dan keamanan ----------------------------------------------------------------


def test_socket_is_private_and_removed_on_stop(daemon: Any) -> None:
    paths, _runtime, server = daemon
    path = socket_path(paths)
    assert stat.S_ISSOCK(path.stat().st_mode)
    assert oct(path.stat().st_mode & 0o777) == "0o600"

    server.stop()

    assert not path.exists()


def test_status_round_trip(daemon: Any) -> None:
    paths, runtime, _server = daemon
    _open(runtime)

    result = call(socket_path(paths), "status")

    assert result["via_daemon"] is True
    assert result["running_pid"] == os.getpid()
    assert result["positions"][0]["symbol"] == SYMBOL
    assert result["daemon"]["mode"] == "paper"
    # B51: transport data pasar aktif per feed (bawaan REST).
    assert result["daemon"]["marketdata"] == {"agent": "rest", "guardian": "rest"}


def test_only_read_and_emergency_methods_exist() -> None:
    # Aturan #2: tidak ada metode yang mengubah batas risiko, allowlist, config, atau kunci.
    assert set(METHODS) == {
        "regime",
        "trade_review",
        "status",
        "positions",
        "pnl",
        "why",
        "market",
        "candles",
        "activity",
        "kill",
        "panic",
        "resume",
        "reconcile",
    }


def test_unknown_method_and_bad_input_are_errors_not_crashes(daemon: Any) -> None:
    paths, _runtime, _server = daemon
    path = socket_path(paths)

    with pytest.raises(RemoteError, match="unknown method"):
        call(path, "set_limits")
    with pytest.raises(RemoteError, match="venue"):
        call(path, "kill", {"venue": 42})
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as raw:
        raw.connect(str(path))
        raw.sendall(b"not json\n")
        reply = json.loads(raw.makefile("rb").readline())
    assert reply["ok"] is False

    assert call(path, "status")["via_daemon"] is True  # server tetap hidup


def test_no_daemon_is_unavailable() -> None:
    paths = _profile()

    with pytest.raises(DaemonUnavailableError):
        call(socket_path(paths), "status", timeout_s=1)


def test_unresponsive_daemon_times_out() -> None:
    paths = _profile()
    path = socket_path(paths)
    silent = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    silent.bind(str(path))
    silent.listen(1)
    try:
        start = time.monotonic()
        with pytest.raises(DaemonUnavailableError):
            call(path, "status", timeout_s=1)
        assert time.monotonic() - start < 3
    finally:
        silent.close()
        path.unlink()


def test_stale_socket_file_is_replaced(daemon: Any) -> None:
    paths, runtime, server = daemon
    server.stop()
    socket_path(paths).write_text("stale", encoding="utf-8")

    fresh = RpcServer(socket_path(paths), daemon_handlers(runtime))
    fresh.start()
    try:
        assert call(socket_path(paths), "status")["via_daemon"] is True
    finally:
        fresh.stop()


# --- kendali darurat ----------------------------------------------------------------------


def test_kill_is_enforced_immediately_and_keeps_stops(daemon: Any) -> None:
    paths, runtime, _server = daemon
    _open(runtime)
    _resting(runtime)

    start = time.monotonic()
    result = call(socket_path(paths), "kill")
    elapsed = time.monotonic() - start

    assert elapsed < 5  # NFR-03
    assert result["mode"] == "kill"
    assert result["cancelled"] == 1  # limit penambah posisi; stop proteksi tetap
    assert runtime.oms.killswitch.state().global_mode == "kill"
    active = runtime.oms.journal.active_orders("paper")
    assert [r.reduce_only for r in active] == [True]


def test_panic_closes_positions_and_resume_needs_the_operator(daemon: Any) -> None:
    paths, runtime, _server = daemon
    _open(runtime)

    result = call(socket_path(paths), "panic")

    assert result["closed"] == 1
    assert result["remaining_positions"] == 0
    resumed = call(socket_path(paths), "resume")
    assert resumed["global_mode"] is None


def test_reconcile_and_pnl(daemon: Any) -> None:
    paths, _runtime, _server = daemon

    assert call(socket_path(paths), "reconcile")["status"] in {"ok", "dust_only"}
    assert "realized_total" in call(socket_path(paths), "pnl")


# --- CLI memakai daemon bila hidup --------------------------------------------------------


def test_cli_uses_the_daemon_when_it_runs(daemon: Any) -> None:
    _paths, runtime, _server = daemon
    _resting(runtime)

    shown = runner.invoke(app, ["status", "-p", "demo"])
    killed = runner.invoke(app, ["kill", "-p", "demo"])

    assert shown.exit_code == 0, shown.output
    assert "via daemon" in shown.output
    assert "market data: agent=rest guardian=rest" in shown.output
    assert killed.exit_code == 0, killed.output
    assert "1 order(s) cancelled" in killed.output


def test_cli_falls_back_to_the_database_without_daemon() -> None:
    _profile()

    killed = runner.invoke(app, ["kill", "-p", "demo"])
    shown = runner.invoke(app, ["status", "-p", "demo"])

    assert killed.exit_code == 0, killed.output
    assert "Kill switch ON" in killed.output
    assert "via daemon" not in shown.output
    assert operator.status("demo").global_mode == "kill"


def test_concurrent_calls_are_served(daemon: Any) -> None:
    paths, _runtime, _server = daemon
    results: list[bool] = []

    def worker() -> None:
        results.append(call(socket_path(paths), "status")["via_daemon"])

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert results == [True] * 8


# --- taos run membuka RPC -----------------------------------------------------------------


def test_taos_run_serves_rpc_and_cleans_up() -> None:
    from taos.run import RunOptions, run_profile  # noqa: PLC0415

    paths = _profile()
    stop = threading.Event()
    output: list[str] = []
    codes: list[int] = []
    thread = threading.Thread(
        target=lambda: codes.append(
            run_profile(RunOptions("demo", tick_interval_s=0.01), write=output.append, stop=stop,
                        market_source=FakeSource())  # type: ignore[arg-type]
        )
    )  # fmt: skip
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not socket_path(paths).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert call(socket_path(paths), "status")["daemon"]["mode"] == "paper"  # type: ignore[index]
    finally:
        stop.set()
        thread.join(10)
    assert codes == [0], output
    assert not socket_path(paths).exists()


def test_long_socket_path_disables_rpc_but_not_the_daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from taos.run import RunOptions, run_profile  # noqa: PLC0415

    monkeypatch.setenv("TAOS_HOME", str(tmp_path / ("x" * 120)))
    _profile()
    stop = threading.Event()
    stop.set()  # langsung berhenti setelah perakitan
    output: list[str] = []

    code = run_profile(
        RunOptions("demo"),
        write=output.append,
        stop=stop,
        market_source=FakeSource(),  # type: ignore[arg-type]
    )

    assert code == 0, output
    assert any("RPC disabled" in line for line in output)


# --- tepi server/klien --------------------------------------------------------------------


def _serve(handlers: dict[str, Any]) -> tuple[Path, RpcServer]:
    paths = _profile()
    server = RpcServer(socket_path(paths), handlers)
    server.start()
    return socket_path(paths), server


def test_handler_crash_is_a_generic_error() -> None:
    def boom(_params: dict[str, object]) -> object:
        raise RuntimeError("secret detail must not leak")

    path, server = _serve({"status": boom})
    try:
        with pytest.raises(RemoteError, match="internal error") as caught:
            call(path, "status")
        assert "secret detail" not in str(caught.value)
    finally:
        server.stop()


def test_oversized_request_is_refused() -> None:
    path, server = _serve({"status": lambda _p: {}})
    try:
        with pytest.raises(RemoteError, match="too large"):
            call(path, "status", {"blob": "x" * (1024 * 1024 + 10)})
    finally:
        server.stop()


def test_non_object_result_is_wrapped_and_garbage_reply_is_unavailable() -> None:
    path, server = _serve({"status": lambda _p: 42})
    try:
        assert call(path, "status") == {"value": 42}
    finally:
        server.stop()

    garbage = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    garbage.bind(str(path))
    garbage.listen(1)

    def reply_garbage() -> None:
        conn, _ = garbage.accept()
        conn.recv(4096)
        conn.sendall(b"[not an object]\n")
        conn.close()

    worker = threading.Thread(target=reply_garbage)
    worker.start()
    try:
        with pytest.raises(DaemonUnavailableError, match="unreadable"):
            call(path, "status", timeout_s=2)
    finally:
        worker.join(5)
        garbage.close()
        path.unlink()


def test_too_many_connections_get_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    from taos.rpc import server as server_module  # noqa: PLC0415

    entered, release = threading.Event(), threading.Event()

    def slow(_params: dict[str, object]) -> object:
        entered.set()
        release.wait(5)
        return {}

    monkeypatch.setattr(server_module, "MAX_CONNECTIONS", 1)
    path, server = _serve({"status": slow})
    first = threading.Thread(target=lambda: call(path, "status"))
    first.start()
    try:
        assert entered.wait(5)  # satu-satunya slot benar-benar terpakai, bukan tebakan waktu
        with pytest.raises(RemoteError, match="busy"):
            call(path, "status")
    finally:
        release.set()
        first.join(5)
        server.stop()


def test_positions_method(daemon: Any) -> None:
    paths, runtime, _server = daemon
    _open(runtime)

    rows = call(socket_path(paths), "positions")["positions"]

    assert rows[0]["symbol"] == SYMBOL
    assert rows[0]["stop_mode"] == "native"


def test_venue_scoped_kill(daemon: Any) -> None:
    paths, runtime, _server = daemon

    result = call(socket_path(paths), "kill", {"venue": "paper"})

    assert result["mode"] == "kill"
    assert runtime.oms.killswitch.state().venues == {"paper": "kill"}


# --- review silang #74 --------------------------------------------------------------------


def test_kill_is_recorded_even_when_the_daemon_answers_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # H1: daemon yang menjawab error tidak boleh membuat kill hilang.
    def busy(_params: dict[str, object]) -> object:
        raise ValueError("daemon busy; try again")

    path, server = _serve({"kill": busy, "panic": busy, "status": busy})
    try:
        killed = runner.invoke(app, ["kill", "-p", "demo"])
    finally:
        server.stop()

    assert killed.exit_code == 0, killed.output
    assert "Kill switch ON" in killed.output
    assert "did not confirm" in killed.output
    assert operator.status("demo").global_mode == "kill"
    del path


def test_kill_handler_crash_still_leaves_kill_recorded() -> None:
    def boom(_params: dict[str, object]) -> object:
        raise RuntimeError("db locked")

    _path, server = _serve({"kill": boom})
    try:
        outcome = operator.kill("demo")
    finally:
        server.stop()

    assert outcome.via_daemon is False
    assert operator.status("demo").global_mode == "kill"


def test_status_falls_back_when_the_daemon_errs_or_speaks_another_version() -> None:
    def boom(_params: dict[str, object]) -> object:
        raise RuntimeError("broken")

    path, server = _serve({"status": boom})
    try:
        assert operator.status("demo").via_daemon is False
    finally:
        server.stop()

    newer = {"global_mode": None, "venue_modes": {}, "brand_new_field": 1, "via_daemon": True}
    server = RpcServer(path, {"status": lambda _p: newer})
    server.start()
    try:
        state = operator.status("demo")
    finally:
        server.stop()
    assert state.via_daemon is True  # field baru dari daemon versi lain diabaikan


def test_stop_waits_for_a_running_handler() -> None:
    # M3: runtime tidak boleh ditutup di bawah handler panic yang masih berjalan.
    started, finished = threading.Event(), threading.Event()

    def slow(_params: dict[str, object]) -> object:
        started.set()
        time.sleep(2)
        finished.set()
        return {}

    path, server = _serve({"panic": slow})
    caller = threading.Thread(target=lambda: call(path, "panic"))
    caller.start()
    assert started.wait(5)

    server.stop()

    assert finished.is_set()
    caller.join(5)


def test_client_refuses_a_path_that_is_not_our_socket() -> None:
    # L2: hanya socket milik user ini (bukan berkas biasa atau symlink).
    paths = _profile()
    path = socket_path(paths)
    path.write_text("not a socket", encoding="utf-8")
    with pytest.raises(DaemonUnavailableError):
        call(path, "status", timeout_s=1)
    path.unlink()
    target = paths.root / "elsewhere.sock"
    server = RpcServer(target, {"status": lambda _p: {}})
    server.start()
    path.symlink_to(target)
    try:
        with pytest.raises(DaemonUnavailableError, match="not a socket"):
            call(path, "status", timeout_s=1)
    finally:
        path.unlink()
        server.stop()


def test_stale_socket_after_a_crash_counts_as_no_daemon() -> None:
    paths = _profile()
    path = socket_path(paths)
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(path))
    dead.close()  # berkas socket tertinggal, tidak ada yang mendengarkan

    outcome = operator.kill("demo")

    assert outcome.unconfirmed == ""
    assert operator.status("demo").global_mode == "kill"
