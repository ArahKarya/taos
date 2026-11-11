"""Socket RPC dan signer: path baru ada setelah siap, dan penolakan "too large" selalu terbaca.

Regresi flaky test (ECONNREFUSED / izin 700 / "DID NOT RAISE already listening" di bawah beban):
dulu path socket muncul saat bind, sebelum chmod dan listen.
"""

import os
import shutil
import socket
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from taos.rpc.client import RemoteError, call
from taos.rpc.server import RpcServer
from taos.signer.protocol import MAX_REQUEST_BYTES
from taos.signer.server import SignerServer, SignerStartupError


@pytest.fixture
def short_dir() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="r", dir="/tmp"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _rpc(path: Path) -> Callable[[], None]:
    server = RpcServer(path, {"status": lambda _p: {}})
    server.start()
    return server.stop


def _signer(path: Path) -> Callable[[], None]:
    uids = frozenset({os.geteuid()})
    server = SignerServer(path, lambda _l: {"pubkey": "x"}, timeout_s=1, allowed_uids=uids)
    server.start()
    return server.stop


@pytest.mark.parametrize("start", [_rpc, _signer])
def test_socket_path_is_absent_until_ready(
    start: Callable[[Path], Callable[[], None]],
    short_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    final = short_dir / "s.sock"
    visible_at_chmod: list[bool] = []
    real_chmod = os.chmod

    def spy(path: Path, mode: int) -> None:
        visible_at_chmod.append(final.exists())
        real_chmod(path, mode)

    monkeypatch.setattr(os, "chmod", spy)
    stop = start(final)
    try:
        assert visible_at_chmod == [False]
        assert final.stat().st_mode & 0o777 == 0o600
    finally:
        stop()


def test_signer_that_loses_the_publish_race_refuses_to_start(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Lapis terakhir di bawah kunci signer.lock: bila kedua pemeriksaan lolos (kunci dan probe
    # dimatikan di sini), link yang tidak menimpa tetap membuat start kedua gagal.
    final = short_dir / "s.sock"
    stop_first = _signer(final)
    monkeypatch.setattr("taos.signer.server.prepare_socket_path", lambda _p: None)
    monkeypatch.setattr(
        "taos.signer.server.acquire_startup_lock", lambda _p: os.open("/dev/null", os.O_RDONLY)
    )
    try:
        inode = final.stat().st_ino
        with pytest.raises(SignerStartupError, match="already listening"):
            _signer(final)
        assert final.stat().st_ino == inode
    finally:
        stop_first()


@pytest.mark.parametrize(("group_access", "expected"), [(False, 0o600), (True, 0o660)])
def test_signer_socket_mode_is_exact(short_dir: Path, *, group_access: bool, expected: int) -> None:
    final = short_dir / "s.sock"
    uids = frozenset({os.geteuid()})
    server = SignerServer(
        final, lambda _l: {}, timeout_s=1, allowed_uids=uids, group_access=group_access
    )
    server.start()
    try:
        assert final.stat().st_mode & 0o777 == expected
    finally:
        server.stop()


def test_rpc_staging_socket_is_bound_under_umask_077(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_chmod = os.chmod
    staged_modes: list[int] = []

    def spy(path: Path, mode: int) -> None:
        staged_modes.append(Path(path).stat().st_mode & 0o777)
        real_chmod(path, mode)

    previous = os.umask(0o022)  # umask longgar yang lazim di proses daemon
    try:
        monkeypatch.setattr(os, "chmod", spy)
        stop = _rpc(short_dir / "s.sock")
        monkeypatch.undo()
        stop()
    finally:
        assert os.umask(previous) == 0o022  # dipulihkan sesudah bind

    assert staged_modes == [0o700]


def test_rpc_client_reads_busy_even_when_its_request_is_cut_off(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Jalur "busy" menjawab dan menutup tanpa membaca permintaan; dulu klien yang masih
    # mengirim mendapat BrokenPipeError -> "daemon did not answer" alih-alih "busy".
    from taos.rpc import server as server_module  # noqa: PLC0415

    entered, release = threading.Event(), threading.Event()

    def slow(_params: dict[str, object]) -> object:
        entered.set()
        release.wait(5)
        return {}

    monkeypatch.setattr(server_module, "MAX_CONNECTIONS", 1)
    path = short_dir / "s.sock"
    server = RpcServer(path, {"status": slow})
    server.start()
    first = threading.Thread(target=lambda: call(path, "status"))
    first.start()
    try:
        assert entered.wait(5)
        with pytest.raises(RemoteError, match="busy"):
            call(path, "status", {"blob": "x" * (512 * 1024)})
    finally:
        release.set()
        first.join(5)
        server.stop()


def test_signer_reply_reaches_a_client_still_sending(short_dir: Path) -> None:
    # Server berhenti membaca di batas+1 byte; tanpa drain klien mendapat EPIPE di sendall.
    final = short_dir / "s.sock"
    stop = _signer(final)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            sock.connect(str(final))
            sock.sendall(b"A" * (MAX_REQUEST_BYTES * 64) + b"\n")
            reply = sock.makefile("rb").readline()
    finally:
        stop()
    assert reply == b'{"pubkey":"x"}\n'
