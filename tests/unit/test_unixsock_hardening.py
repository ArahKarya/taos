"""`taos.unixsock` sesudah review keamanan: nama staging, umask, link, sapu sisa, tenggat drain."""

import os
import re
import shutil
import socket
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from taos import unixsock
from taos.unixsock import (
    MAX_SOCKET_PATH,
    SocketPathTooLongError,
    drain_and_close,
    listen_unix,
    staging_path,
)


@pytest.fixture
def short_dir() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="u", dir="/tmp"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _entries(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def test_staging_name_has_64_bits_of_entropy(short_dir: Path) -> None:
    assert re.fullmatch(r"\.[0-9a-f]{16}", staging_path(short_dir / "s.sock").name)


def test_staging_path_too_long_is_refused_with_a_clear_message(short_dir: Path) -> None:
    # Path akhir masih muat, tetapi nama sementara (17 byte) tidak: gagal jelas, bukan OSError.
    parent = short_dir / ("d" * (MAX_SOCKET_PATH - len(str(short_dir)) - 9))
    parent.mkdir()
    final = parent / "s.sock"
    assert len(str(final)) <= MAX_SOCKET_PATH

    with pytest.raises(SocketPathTooLongError, match="too long"):
        listen_unix(final, mode=0o600, backlog=1)

    assert _entries(parent) == []


def test_bind_happens_under_umask_077(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Socket sementara tidak pernah lebih longgar dari pemiliknya saja, juga untuk daemon RPC.
    real_umask, real_chmod = os.umask, os.chmod
    masks: list[int] = []
    modes: list[int] = []

    def spy_umask(mask: int) -> int:
        masks.append(mask)
        return real_umask(mask)

    def spy_chmod(path: Path, mode: int) -> None:
        modes.append(Path(path).stat().st_mode & 0o777)
        real_chmod(path, mode)

    previous = real_umask(0o022)
    try:
        monkeypatch.setattr(unixsock.os, "umask", spy_umask)
        monkeypatch.setattr(unixsock.os, "chmod", spy_chmod)
        listen_unix(short_dir / "s.sock", mode=0o600, backlog=1).close()
        monkeypatch.undo()
    finally:
        restored = real_umask(previous)

    assert masks == [0o077, 0o022]  # diketatkan di sekitar bind, lalu dipulihkan
    assert modes == [0o700]
    assert restored == 0o022


class _ListenFails(socket.socket):
    def listen(self, backlog: int = 0, /) -> None:
        raise OSError("injected listen failure")


def _raise_os_error(*_args: object, **_kwargs: object) -> None:
    raise OSError("injected failure")


def _fail_chmod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unixsock.os, "chmod", _raise_os_error)


def _fail_listen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unixsock.socket, "socket", _ListenFails)


def _fail_link(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unixsock.os, "link", _raise_os_error)


@pytest.mark.parametrize("inject", [_fail_chmod, _fail_listen, _fail_link])
def test_staging_entry_is_removed_when_a_step_fails(
    inject: Callable[[pytest.MonkeyPatch], None], short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inject(monkeypatch)

    with pytest.raises(OSError, match="injected"):
        listen_unix(short_dir / "s.sock", mode=0o600, backlog=1)

    assert _entries(short_dir) == []


def test_link_does_not_follow_symlinks_and_its_result_is_verified(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    final = short_dir / "s.sock"
    calls: list[dict[str, object]] = []

    def swapped(_src: Path, dst: Path, **kwargs: object) -> None:
        calls.append(kwargs)
        Path(dst).write_text("not our socket", encoding="utf-8")  # path diganti pihak lain

    monkeypatch.setattr(unixsock.os, "link", swapped)

    with pytest.raises(OSError, match="not the socket"):
        listen_unix(final, mode=0o600, backlog=1)

    assert calls == [{"follow_symlinks": False}]
    assert final.read_text(encoding="utf-8") == "not our socket"  # milik orang lain: dibiarkan
    assert _entries(short_dir) == ["s.sock"]


def test_stale_staging_sockets_of_ours_are_swept(short_dir: Path) -> None:
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(short_dir / ".0123456789abcdef"))
    dead.close()  # sisa start yang mati di tengah jalan
    (short_dir / ".fedcba9876543210").write_text("regular file: not a staging socket")
    (short_dir / ".keep").write_text("x")

    listen_unix(short_dir / "s.sock", mode=0o600, backlog=1).close()

    assert _entries(short_dir) == [".fedcba9876543210", ".keep", "s.sock"]


def _idle_connection(short_dir: Path) -> tuple[socket.socket, socket.socket, socket.socket]:
    path = short_dir / "s.sock"
    server = listen_unix(path, mode=0o600, backlog=1)
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.connect(str(path))
    conn, _ = server.accept()
    return server, client, conn


def test_drain_never_outlives_the_connection_deadline(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(unixsock, "LINGER_S", 30.0)
    server, client, conn = _idle_connection(short_dir)
    try:
        start = time.monotonic()
        drain_and_close(conn, deadline=start + 0.2)  # klien diam dan tidak pernah menutup
        assert time.monotonic() - start < 2
        assert conn.fileno() == -1
    finally:
        client.close()
        server.close()


def test_drain_is_skipped_when_the_deadline_is_spent(short_dir: Path) -> None:
    server, client, conn = _idle_connection(short_dir)
    try:
        start = time.monotonic()
        drain_and_close(conn, deadline=start - 1)
        assert time.monotonic() - start < 0.5
        assert conn.fileno() == -1
    finally:
        client.close()
        server.close()
