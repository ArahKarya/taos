"""Review U3 L1: `rpc-ui.sock` memeriksa uid peer dari kernel (SO_PEERCRED / LOCAL_PEERCRED)."""

import logging
import os
import shutil
import socket
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path

import pytest

import taos.run
from taos.rpc.client import DaemonUnavailableError, call
from taos.rpc.peercred import (
    DASHBOARD_USER_ENV,
    PeerCredError,
    dashboard_user,
    peer_uid,
    peercred_supported,
    ui_allowed_uids,
)
from taos.rpc.server import RpcServer, ui_socket_path
from taos.run import serve_ui_rpc
from taos.runtime import build_paper_runtime
from tests.integration.rpc.test_rpc import _profile
from tests.integration.test_operator import FakeSource

NEEDS_PEERCRED = pytest.mark.skipif(not peercred_supported(), reason="no peercred on platform")


@pytest.fixture
def sock_dir() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="t", dir="/tmp"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _serve(path: Path, calls: list[str], **kwargs: object) -> RpcServer:
    def ping(_params: dict[str, object]) -> object:
        calls.append("ping")
        return {"value": "pong"}

    server = RpcServer(path / "ui.sock", {"ping": ping}, **kwargs)  # pyright: ignore[reportArgumentType]
    server.start()
    return server


def _raw(path: Path) -> bytes:
    """b"" = ditutup tanpa jawaban. Server menutup tepat setelah accept, jadi kirim bisa kalah
    balapan dengan penutupan itu (EPIPE/ECONNRESET, sering di bawah -n auto): sama-sama ditutup."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(3)
        conn.connect(str(path / "ui.sock"))
        try:
            conn.sendall(b'{"method": "ping", "params": {}}\n')
            return conn.recv(4096)
        except (BrokenPipeError, ConnectionResetError):
            return b""


@NEEDS_PEERCRED
def test_kernel_reports_our_own_uid() -> None:
    left, right = socket.socketpair(socket.AF_UNIX)
    with left, right:
        assert peer_uid(left) == os.getuid()


@NEEDS_PEERCRED
def test_allowed_uid_is_served(sock_dir: Path) -> None:
    calls: list[str] = []
    server = _serve(sock_dir, calls, allowed_uids=frozenset({os.getuid()}))
    try:
        assert call(sock_dir / "ui.sock", "ping", {}) == {"value": "pong"}
    finally:
        server.stop()
    assert calls == ["ping"]


@NEEDS_PEERCRED
def test_foreign_uid_is_closed_unprocessed_and_logged_once(
    sock_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    other = os.getuid() + 12345  # uid test tidak ada di himpunan: sama dengan user asing
    server = _serve(sock_dir, calls, allowed_uids=frozenset({0, other}))
    try:
        with caplog.at_level(logging.WARNING, logger="taos.rpc"):
            answers = [_raw(sock_dir) for _ in range(3)]
    finally:
        server.stop()
    assert answers == [b"", b"", b""]  # ditutup tanpa jawaban
    assert calls == []
    refused = [r for r in caplog.records if "refused a connection" in r.getMessage()]
    assert len(refused) == 1  # sekali per uid per menit
    assert str(os.getuid()) in refused[0].getMessage()


def test_kernel_failure_is_refused(sock_dir: Path) -> None:
    def broken(_conn: socket.socket) -> int | None:
        raise PeerCredError("no creds")

    calls: list[str] = []
    server = _serve(sock_dir, calls, allowed_uids=frozenset({os.getuid()}), uid_of=broken)
    try:
        assert _raw(sock_dir) == b""
    finally:
        server.stop()
    assert calls == []


def test_platform_without_peercred_falls_back_to_file_permissions(sock_dir: Path) -> None:
    calls: list[str] = []
    server = _serve(sock_dir, calls, allowed_uids=frozenset({0}), uid_of=lambda _c: None)
    try:
        assert call(sock_dir / "ui.sock", "ping", {}) == {"value": "pong"}
    finally:
        server.stop()


def test_rpc_sock_without_allowlist_never_checks(sock_dir: Path) -> None:
    def explode(_conn: socket.socket) -> int | None:
        raise AssertionError("rpc.sock must not check peer credentials")

    calls: list[str] = []
    server = _serve(sock_dir, calls, uid_of=explode)
    try:
        assert call(sock_dir / "ui.sock", "ping", {}) == {"value": "pong"}
    finally:
        server.stop()


def test_allowed_uids_include_root_daemon_and_dashboard_user() -> None:
    me = os.getuid()
    assert ui_allowed_uids("no-such-user-taos-xyz") == frozenset({0, me})
    root_name = "root"
    assert ui_allowed_uids(root_name) == frozenset({0, me})


def test_dashboard_user_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DASHBOARD_USER_ENV, raising=False)
    assert dashboard_user("taos-dash") == "taos-dash"
    monkeypatch.setenv(DASHBOARD_USER_ENV, "web")
    assert dashboard_user("taos-dash") == "web"


@NEEDS_PEERCRED
def test_serve_ui_rpc_wires_the_uid_allowlist(
    monkeypatch: pytest.MonkeyPatch, sock_dir: Path
) -> None:
    monkeypatch.setenv("TAOS_HOME", str(sock_dir))
    monkeypatch.setattr(taos.run, "ui_allowed_uids", lambda _user: frozenset({0}))
    paths = _profile()
    built = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    try:
        with ExitStack() as stack:
            assert serve_ui_rpc(paths, built, stack, lambda _line: None) is not None
            # Ditutup tanpa jawaban; bila penutupan menang balapan dengan kirim = BrokenPipe.
            pattern = "without a reply|BrokenPipeError|ConnectionResetError"
            with pytest.raises(DaemonUnavailableError, match=pattern):
                call(ui_socket_path(paths), "hello", {})
    finally:
        built.close()
