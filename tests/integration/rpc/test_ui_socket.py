"""U3 (B60): socket UI `rpc-ui.sock` untuk dashboard — allowlist, slot sendiri, izin grup."""

import os
import shutil
import stat
import tempfile
import threading
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest

from taos.config.profile import ProfilePaths
from taos.dashboard.daemon import NO_UI_SOCKET, DaemonReader, DaemonReadError
from taos.rpc.client import RemoteError, call
from taos.rpc.handlers import DaemonControl
from taos.rpc.server import RpcServer, socket_path, ui_socket_path
from taos.rpc.ui_handlers import UI_METHODS, ui_handlers
from taos.run import serve_ui_rpc
from taos.runtime import TradingRuntime, build_paper_runtime, profile_lock
from tests.integration.rpc.test_rpc import _profile
from tests.integration.test_operator import FakeSource

FORBIDDEN = (
    "kill",
    "panic",
    "resume",
    "reconcile",
    "status",
    "positions",
    "pnl",
    "why",
    "trade_review",
)


@pytest.fixture(autouse=True)
def _short_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = Path(tempfile.mkdtemp(prefix="t", dir="/tmp"))
    monkeypatch.setenv("TAOS_HOME", str(home))
    yield home
    shutil.rmtree(home, ignore_errors=True)


@pytest.fixture
def runtime() -> Iterator[tuple[ProfilePaths, TradingRuntime]]:
    paths = _profile()
    built = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield paths, built
    built.close()


def _serve(paths: ProfilePaths, runtime: TradingRuntime) -> tuple[ExitStack, RpcServer]:
    stack = ExitStack()
    server = serve_ui_rpc(paths, runtime, stack, lambda _line: None)
    assert server is not None
    return stack, server


def test_registry_is_exactly_the_allowlist(runtime: Any) -> None:
    _paths, built = runtime
    registry = ui_handlers(DaemonControl(built))

    assert set(registry) == {"market", "candles", "activity", "regime", "ui.hello"}
    assert set(registry) <= UI_METHODS
    assert not set(FORBIDDEN) & UI_METHODS
    with pytest.raises(ValueError, match="not a UI action method"):
        ui_handlers(DaemonControl(built), {"kill": lambda _p: {}})


@pytest.mark.parametrize("method", FORBIDDEN)
def test_ui_socket_refuses_non_allowlisted_methods(runtime: Any, method: str) -> None:
    paths, built = runtime
    stack, _server = _serve(paths, built)
    with stack:
        with pytest.raises(RemoteError, match="unknown method"):
            call(ui_socket_path(paths), method)
        assert built.oms.killswitch.state().global_mode is None


def test_sabotage_full_registry_on_ui_socket_would_allow_kill(runtime: Any) -> None:
    """Bukti test di atas bermakna: dengan registry penuh, `kill` lewat socket yang sama jalan."""
    paths, built = runtime
    server = RpcServer(ui_socket_path(paths), DaemonControl(built).handlers())
    server.start()
    try:
        call(ui_socket_path(paths), "kill")
        assert built.oms.killswitch.state().global_mode == "kill"
    finally:
        server.stop()


def test_hello_and_reads_work(runtime: Any) -> None:
    paths, built = runtime
    stack, _server = _serve(paths, built)
    with stack:
        hello = call(ui_socket_path(paths), "ui.hello")
        market = call(ui_socket_path(paths), "market")

    assert hello["methods"] == ["activity", "candles", "market", "regime", "ui.hello"]
    assert market["venue"] == "paper"


def test_ui_socket_mode_follows_profile_sharing(runtime: Any) -> None:
    paths, built = runtime
    stack, _server = _serve(paths, built)
    with stack:
        assert stat.S_IMODE(ui_socket_path(paths).stat().st_mode) == 0o600
    os.chown(paths.root, -1, os.getgid())  # setgid hanya bertahan untuk grup milik user ini
    paths.root.chmod(0o2750)
    stack, _server = _serve(paths, built)
    with stack:
        assert stat.S_IMODE(ui_socket_path(paths).stat().st_mode) == 0o660
    paths.root.chmod(0o700)


def test_ui_socket_has_its_own_slots(runtime: Any) -> None:
    """Web yang menghabiskan slot socket UI tidak pernah memakan slot `rpc.sock` (`taos kill`)."""
    paths, built = runtime
    entered, release = threading.Event(), threading.Event()

    def slow(_params: dict[str, object]) -> object:
        entered.set()
        release.wait(5)
        return {}

    ui = RpcServer(ui_socket_path(paths), {"ui.hello": slow}, max_connections=1)
    full = RpcServer(socket_path(paths), DaemonControl(built).handlers())
    ui.start()
    full.start()
    hog = threading.Thread(target=lambda: call(ui_socket_path(paths), "ui.hello"))
    hog.start()
    try:
        assert entered.wait(5)
        with pytest.raises(RemoteError, match="busy"):
            call(ui_socket_path(paths), "ui.hello")
        assert call(socket_path(paths), "status")["via_daemon"] is True
    finally:
        release.set()
        hog.join(5)
        ui.stop()
        full.stop()


def test_reader_explains_old_daemon_without_ui_socket(runtime: Any) -> None:
    paths, built = runtime
    full = RpcServer(socket_path(paths), DaemonControl(built).handlers())
    full.start()
    try:
        with profile_lock(paths), pytest.raises(DaemonReadError, match="no UI socket"):
            DaemonReader().read(paths, "market")
    finally:
        full.stop()
    assert "restart taos run" in NO_UI_SOCKET


def test_reader_never_touches_rpc_sock(runtime: Any) -> None:
    paths, built = runtime
    seen: list[Path] = []

    def caller(path: Path, method: str, params: dict[str, object], **kw: object) -> dict[str, Any]:
        seen.append(path)
        return {"ok": True, "method": method, "owner": kw.get("owner")}

    DaemonReader(caller=caller).read(paths, "market")

    assert seen == [ui_socket_path(paths)]
    assert built is not None
