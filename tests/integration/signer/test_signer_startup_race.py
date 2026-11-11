"""Dua signer yang start bersamaan di atas socket basi: tepat satu yang hidup (review keamanan).

Interleaving dibuat deterministik tanpa sleep: probe `_is_listening` milik signer kedua menjalankan
start signer pertama sampai selesai, persis di jendela antara probe dan `unlink`.
"""

import os
import shutil
import socket
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from taos.signer import server as server_module
from taos.signer.server import SignerServer, SignerStartupError


@pytest.fixture
def short_dir() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="q", dir="/tmp"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _server(path: Path, who: str) -> SignerServer:
    uids = frozenset({os.geteuid()})
    return SignerServer(path, lambda _l: {"who": who}, timeout_s=1, allowed_uids=uids)


def _stale_socket(path: Path) -> None:
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(path))
    dead.close()  # tidak listen: sisa signer yang mati


def _who_answers(path: Path) -> bytes:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        sock.connect(str(path))
        sock.sendall(b"{}\n")
        return sock.makefile("rb").readline()


def _try_start(server: SignerServer) -> str:
    try:
        server.start()
    except SignerStartupError as exc:
        return str(exc)
    return "started"


def test_second_signer_is_refused_while_the_first_holds_the_lock(short_dir: Path) -> None:
    final = short_dir / "s.sock"
    first, second = _server(final, "first"), _server(final, "second")
    first.start()
    try:
        inode = final.stat().st_ino
        with pytest.raises(SignerStartupError, match="already running"):
            second.start()
        assert final.stat().st_ino == inode
        assert _who_answers(final) == b'{"who":"first"}\n'
        assert (short_dir / "s.lock").stat().st_mode & 0o777 == 0o600
    finally:
        first.stop()
    second.start()  # kunci dilepas saat stop
    second.stop()


def test_concurrent_start_on_a_stale_socket_leaves_exactly_one_live_signer(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    final = short_dir / "s.sock"
    _stale_socket(final)
    first, second = _server(final, "first"), _server(final, "second")
    real_probe = server_module._is_listening  # pyright: ignore[reportPrivateUsage]
    outcome: dict[str, str] = {}

    def probe_then_let_first_run(path: Path) -> bool:
        listening = real_probe(path)
        if "first" not in outcome:  # hanya probe signer kedua; probe signer pertama asli
            outcome["first"] = "pending"
            outcome["first"] = _try_start(first)
        return listening

    monkeypatch.setattr(server_module, "_is_listening", probe_then_let_first_run)
    outcome["second"] = _try_start(second)
    live = [name for name, result in outcome.items() if result == "started"]
    try:
        assert len(live) == 1, outcome
        assert _who_answers(final) == f'{{"who":"{live[0]}"}}\n'.encode()
    finally:
        for name in live:
            (first if name == "first" else second).stop()


def test_socket_replaced_between_probe_and_unlink_is_left_alone(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Pemeriksaan inode sendiri (kunci dimatikan): path yang berganti sesudah probe tidak dihapus.
    final = short_dir / "s.sock"
    _stale_socket(final)
    monkeypatch.setattr(server_module, "acquire_startup_lock", lambda _p: os.open("/dev/null", 0))
    replacement = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    replaced: list[int] = []

    def probe_then_replace(path: Path) -> bool:
        path.unlink()
        replacement.bind(str(path))  # signer lain mempublikasikan socket-nya di sini
        replaced.append(path.stat().st_ino)
        return False

    monkeypatch.setattr(server_module, "_is_listening", probe_then_replace)
    try:
        with pytest.raises(SignerStartupError, match="changed"):
            server_module.prepare_socket_path(final)
        assert final.stat().st_ino == replaced[0]
    finally:
        replacement.close()


def test_refused_signer_stop_does_not_remove_the_live_socket(short_dir: Path) -> None:
    final = short_dir / "s.sock"
    first, second = _server(final, "first"), _server(final, "second")
    first.start()
    try:
        with pytest.raises(SignerStartupError):
            second.start()
        second.stop()  # pembersihan pemanggil yang ceroboh
        assert _who_answers(final) == b'{"who":"first"}\n'
    finally:
        first.stop()
