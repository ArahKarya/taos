"""`taos.unixsock`: socket server baru terlihat saat siap, dan penolakan sampai ke klien."""

import os
import shutil
import socket
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from taos import unixsock
from taos.unixsock import drain_and_close, listen_unix, send_request

PAYLOAD = b"x" * (1024 * 1024)  # jauh di atas buffer socket Unix (8 KiB di macOS)
REJECTION = b'{"rejected":"request too large"}\n'


@pytest.fixture
def short_dir() -> Iterator[Path]:
    # sun_path dibatasi ~104 byte (macOS): tmp_path pytest terlalu panjang.
    path = Path(tempfile.mkdtemp(prefix="u", dir="/tmp"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def test_path_appears_only_after_chmod_and_listen(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    final = short_dir / "s.sock"
    seen_at_chmod: list[bool] = []
    real_chmod = os.chmod

    def spy(path: Path, mode: int) -> None:
        seen_at_chmod.append(final.exists())
        real_chmod(path, mode)

    monkeypatch.setattr(unixsock.os, "chmod", spy)
    sock = listen_unix(final, mode=0o600, backlog=1)
    try:
        assert seen_at_chmod == [False]
        assert final.stat().st_mode & 0o777 == 0o600
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(final))  # sudah listen begitu path ada
    finally:
        sock.close()
    assert sorted(p.name for p in short_dir.iterdir()) == ["s.sock"]  # nama sementara dihapus


def test_existing_path_is_never_replaced(short_dir: Path) -> None:
    final = short_dir / "s.sock"
    final.write_text("planted", encoding="utf-8")

    with pytest.raises(FileExistsError):
        listen_unix(final, mode=0o600, backlog=1)

    assert final.read_text(encoding="utf-8") == "planted"
    assert sorted(p.name for p in short_dir.iterdir()) == ["s.sock"]


def _reject_after(sock: socket.socket, nbytes: int, *, drain: bool) -> None:
    conn, _ = sock.accept()
    conn.recv(nbytes)
    conn.sendall(REJECTION)
    if drain:
        drain_and_close(conn)
    else:
        conn.close()


def _send_then_read(path: Path) -> bytes:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect(str(path))
        client.sendall(PAYLOAD + b"\n")
        return client.makefile("rb").readline()


def test_rejection_reaches_a_client_still_sending(short_dir: Path) -> None:
    path = short_dir / "s.sock"
    server = listen_unix(path, mode=0o600, backlog=1)
    worker = threading.Thread(target=_reject_after, args=(server, 100), kwargs={"drain": True})
    worker.start()
    try:
        assert _send_then_read(path) == REJECTION
    finally:
        worker.join(5)
        server.close()


def test_plain_close_breaks_a_client_still_sending(short_dir: Path) -> None:
    # Kontrol: tanpa drain klien gagal di sendall; inilah sumber flaky test "too large".
    path = short_dir / "s.sock"
    server = listen_unix(path, mode=0o600, backlog=1)
    worker = threading.Thread(target=_reject_after, args=(server, 100), kwargs={"drain": False})
    worker.start()
    try:
        with pytest.raises(OSError):  # noqa: PT011 - EPIPE atau ECONNRESET, tergantung OS
            _send_then_read(path)
    finally:
        worker.join(5)
        server.close()


def test_client_reads_the_reply_of_a_server_that_closed_early(short_dir: Path) -> None:
    # Server "busy" menjawab lalu menutup tanpa membaca: jawabannya tetap sampai ke klien.
    path = short_dir / "s.sock"
    server = listen_unix(path, mode=0o600, backlog=1)
    worker = threading.Thread(target=_reject_after, args=(server, 100), kwargs={"drain": False})
    worker.start()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(str(path))
            send_request(client, PAYLOAD + b"\n")
            assert client.makefile("rb").readline() == REJECTION
    finally:
        worker.join(5)
        server.close()


def test_drain_is_bounded_for_a_client_that_never_closes(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(unixsock, "LINGER_S", 0.2)
    path = short_dir / "s.sock"
    server = listen_unix(path, mode=0o600, backlog=1)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(path))
            conn, _ = server.accept()
            drain_and_close(conn)  # klien diam dan tidak menutup: kembali setelah LINGER_S
            assert conn.fileno() == -1
    finally:
        server.close()
