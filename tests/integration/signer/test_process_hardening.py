"""Pengetatan proses/socket dari review #133: H1 (peer cred, core dump), M3, L1, L2."""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from taos.signer import peercred
from taos.signer.app import ensure_private_dir
from taos.signer.server import SignerServer, SignerStartupError
from taos.unixsock import send_request

REPLY = {"pubkey": "x"}


def _short_dir() -> Path:
    import tempfile  # noqa: PLC0415

    return Path(tempfile.mkdtemp(prefix="h", dir="/tmp"))


def _server(path: Path, **kw: object) -> tuple[SignerServer, list[bytes]]:
    seen: list[bytes] = []

    def handler(line: bytes) -> dict[str, str]:
        seen.append(line)
        return REPLY

    params: dict[str, object] = {"timeout_s": 1, "allowed_uids": frozenset({os.geteuid()})}
    server = SignerServer(path, handler, **{**params, **kw})  # type: ignore[arg-type]
    server.start()
    return server, seen


def _ask(path: Path, payload: bytes = b'{"op":"pubkey"}\n') -> bytes:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        sock.connect(str(path))
        # Seperti SignerClient: peer yang ditolak dijawab lalu ditutup sebelum permintaan dibaca,
        # jadi `sendall` bisa kena EPIPE padahal penolakannya sudah ada di buffer (flaky dulu).
        send_request(sock, payload)
        return sock.makefile("rb").readline()


# --- H1a: kredensial peer -----------------------------------------------------------------


def test_peer_uid_is_reported_for_unix_socket() -> None:
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with left, right:
        assert peercred.peer_uid(left) == os.geteuid()


def test_peer_with_unlisted_uid_rejected_before_request_is_read() -> None:
    path = _short_dir() / "s.sock"
    server, seen = _server(path, allowed_uids=frozenset({os.geteuid() + 4242}))
    try:
        reply = _ask(path)
    finally:
        server.stop()

    assert json.loads(reply) == {"rejected": "peer is not allowed"}
    assert seen == []


def test_listed_peer_uid_is_served() -> None:
    path = _short_dir() / "s.sock"
    server, seen = _server(path)
    try:
        assert json.loads(_ask(path)) == REPLY
    finally:
        server.stop()
    assert len(seen) == 1


def test_unverifiable_peer_refused_without_dev_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(peercred, "peer_uid", lambda sock: None)
    path = _short_dir() / "s.sock"
    server, seen = _server(path)
    try:
        reply = _ask(path)
    finally:
        server.stop()

    assert json.loads(reply) == {"rejected": "peer credentials unavailable"}
    assert seen == []


def test_unverifiable_peer_allowed_with_dev_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(peercred, "peer_uid", lambda sock: None)
    path = _short_dir() / "s.sock"
    server, _ = _server(path, allow_unverified=True)
    try:
        assert json.loads(_ask(path)) == REPLY
    finally:
        server.stop()


# --- M3: tenggat total per koneksi ----------------------------------------------------------


def test_slow_drip_client_is_cut_off_at_total_deadline() -> None:
    path = _short_dir() / "s.sock"
    server, seen = _server(path, timeout_s=1)
    closed_after: list[float] = []
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.connect(str(path))
            start = time.monotonic()
            try:
                for _ in range(20):  # 1 byte tiap 0,2 s: tiap recv selesai sebelum timeout
                    sock.sendall(b" ")
                    time.sleep(0.2)
            except OSError:
                pass
            closed_after.append(time.monotonic() - start)
    finally:
        server.stop()

    assert seen == []
    assert closed_after[0] < 2.5


# --- L2: umask di sekitar bind ------------------------------------------------------------


def test_bind_happens_under_restrictive_umask(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    real = os.umask

    def spy(mask: int) -> int:
        calls.append(mask)
        return real(mask)

    monkeypatch.setattr("taos.signer.server.os.umask", spy)
    path = _short_dir() / "s.sock"
    server, _ = _server(path)
    server.stop()

    assert calls[0] == 0o077
    assert len(calls) == 2  # dipulihkan sesudah bind


# --- H1b: tanpa core dump -----------------------------------------------------------------


def test_harden_process_disables_core_dumps() -> None:
    code = (
        "import resource; from taos.signer.hardening import harden_process; harden_process(); "
        "print(resource.getrlimit(resource.RLIMIT_CORE))"
    )
    out = subprocess.run(  # noqa: S603 - interpreter test sendiri
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout

    assert out.strip() == "(0, 0)"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="prctl hanya di Linux")
def test_harden_process_clears_dumpable_on_linux() -> None:
    code = (
        "import ctypes; from taos.signer.hardening import harden_process; harden_process(); "
        "print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0))"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout

    assert out.strip() == "0"


# --- L1: folder signer milik user ---------------------------------------------------------


def test_private_dir_owned_by_someone_else_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "signer"
    target.mkdir(mode=0o700)
    monkeypatch.setattr("taos.signer.app.os.geteuid", lambda: os.getuid() + 1)

    with pytest.raises(SignerStartupError, match="owned by another user"):
        ensure_private_dir(target)


def test_group_mode_allows_750_but_not_group_write(tmp_path: Path) -> None:
    target = tmp_path / "signer"
    target.mkdir(mode=0o750)
    target.chmod(0o750)

    ensure_private_dir(target, group_access=True)
    with pytest.raises(SignerStartupError, match="must be 700"):
        ensure_private_dir(target)
    target.chmod(0o770)
    with pytest.raises(SignerStartupError, match="must be 750"):
        ensure_private_dir(target, group_access=True)


def test_group_mode_socket_is_660() -> None:
    path = _short_dir() / "s.sock"
    server, _ = _server(path, group_access=True)
    try:
        assert path.stat().st_mode & 0o777 == 0o660
    finally:
        server.stop()
