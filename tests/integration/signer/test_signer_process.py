"""`taos signer` ujung ke ujung lewat socket Unix: izin, protokol, dan kerahasiaan kunci (F7-2)."""

import json
import os
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from solders.keypair import Keypair
from typer.testing import CliRunner

from taos.cli import app
from taos.config.profile import ProfilePaths, init_profile
from taos.signer.app import run_signer
from taos.signer.client import SignerClient, SignerRejectedError, SignerUnavailableError
from taos.signer.paths import SignerPaths, signer_paths
from taos.signer.server import SignerServer, SignerStartupError, prepare_socket_path
from tests.unit.signer import txbuild as tb

PROFILE = "sol"
SIGNER_CONFIG = f"""
signer:
  mints:
    SOL: {{mint: {tb.WSOL}, decimals: 9, max_in_per_tx: 0.5, max_in_per_day: 1}}
    USDC: {{mint: {tb.USDC}, decimals: 6, max_in_per_tx: 50, max_in_per_day: 100}}
  max_compute_unit_price_micro_lamports: 100000
  allow_swap: true
"""


@pytest.fixture(autouse=True)
def _short_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # Path socket Unix dibatasi ~104 byte (macOS): TAOS_HOME pendek khusus test socket.
    home = Path(tempfile.mkdtemp(prefix="s", dir="/tmp"))
    monkeypatch.setenv("TAOS_HOME", str(home))
    yield home
    shutil.rmtree(home, ignore_errors=True)


def _profile(keypair: Keypair, *, key_text: str | None = None, mode: int = 0o600) -> SignerPaths:
    paths = init_profile(PROFILE).paths
    paths.config.write_text(SIGNER_CONFIG, encoding="utf-8")
    spaths = signer_paths(paths)
    spaths.root.mkdir(mode=0o700)
    spaths.key.write_text(key_text if key_text is not None else str(keypair))
    spaths.key.chmod(mode)
    return spaths


class Running:
    def __init__(self, spaths: SignerPaths) -> None:
        self.spaths = spaths
        self.stop = threading.Event()
        self.output: list[str] = []
        self.code: list[int] = []
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        self.code.append(
            run_signer(PROFILE, write=self.output.append, stop=self.stop, quotes=tb.FakeQuotes())
        )

    def __enter__(self) -> "Running":
        self.thread.start()
        deadline = time.monotonic() + 5
        while not self.spaths.socket.exists() and time.monotonic() < deadline:
            if self.code:
                raise AssertionError(f"signer exited: {self.output}")
            time.sleep(0.01)
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop.set()
        self.thread.join(5)


def test_signer_signs_over_socket_and_never_leaks_the_key(keypair: Keypair) -> None:
    spaths = _profile(keypair)
    client = SignerClient(spaths.socket)
    wallet = keypair.pubkey()

    with Running(spaths) as running:
        assert os.stat(spaths.socket).st_mode & 0o777 == 0o600
        assert client.pubkey() == str(wallet)
        signed = client.sign(tb.encode_v0(wallet, tb.sol_to_usdc(wallet)), tb.swap_context())
        with pytest.raises(SignerRejectedError, match="fee payer"):
            client.sign(tb.encode_v0(tb.OTHER, tb.sol_to_usdc(wallet)), tb.swap_context())
        with pytest.raises(SignerRejectedError):
            client.sign("garbage", tb.swap_context())

    assert running.code == [0]
    assert not spaths.socket.exists()
    assert tb.decode(signed).verify_with_results() == [True]
    _assert_key_absent(keypair, spaths, [signed, *running.output])


def _assert_key_absent(keypair: Keypair, spaths: SignerPaths, texts: list[str]) -> None:
    secrets = [str(keypair), bytes(keypair).hex(), json.dumps(list(bytes(keypair)))]
    secrets.append(json.dumps(list(bytes(keypair))).replace(" ", ""))
    logs = "".join(p.read_text() for p in spaths.logs.iterdir())
    with sqlite3.connect(spaths.db) as conn:
        rows = conn.execute("SELECT * FROM signer_decisions").fetchall()
    dump = "\n".join([logs, repr(rows), *texts])
    assert "signer rejected" in logs
    assert len(rows) == 3
    for secret in secrets:
        assert secret not in dump
    assert bytes(keypair)[:32] not in spaths.db.read_bytes()


def test_cli_refuses_loose_key_permissions(keypair: Keypair) -> None:
    spaths = _profile(keypair, mode=0o644)

    result = CliRunner().invoke(app, ["signer", "--profile", PROFILE])

    assert result.exit_code == 1
    assert "chmod 600" in result.output
    assert not spaths.socket.exists()


def test_refuses_group_accessible_signer_dir(keypair: Keypair) -> None:
    spaths = _profile(keypair)
    spaths.root.chmod(0o750)
    output: list[str] = []

    assert run_signer(PROFILE, write=output.append) == 1
    assert "must be 700" in output[0]


def test_refuses_missing_key(keypair: Keypair) -> None:
    spaths = _profile(keypair)
    spaths.key.unlink()
    output: list[str] = []

    assert run_signer(PROFILE, write=output.append) == 1
    assert "not found" in output[0]


def test_bad_key_content_is_not_printed(keypair: Keypair) -> None:
    _profile(keypair, key_text="leakme-" + "A" * 40)
    output: list[str] = []

    assert run_signer(PROFILE, write=output.append) == 1
    assert "leakme" not in output[0]


def test_refuses_existing_regular_file_at_socket_path(keypair: Keypair) -> None:
    spaths = _profile(keypair)
    spaths.socket.write_text("planted")
    output: list[str] = []

    assert run_signer(PROFILE, write=output.append) == 1
    assert "not a socket" in output[0]
    assert spaths.socket.read_text() == "planted"


def test_refuses_when_another_signer_listens(keypair: Keypair) -> None:
    spaths = _profile(keypair)
    with Running(spaths), pytest.raises(SignerStartupError, match="already listening"):
        prepare_socket_path(spaths.socket)


def test_replaces_stale_socket_of_dead_signer(tmp_path: Path) -> None:
    path = Path(tempfile.mkdtemp(prefix="k", dir="/tmp")) / "x.sock"
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(path))
    stale.close()  # tidak listen: seperti signer yang mati

    server = SignerServer(
        path, lambda line: {"rejected": "x"}, timeout_s=1, allowed_uids=frozenset({os.geteuid()})
    )
    server.start()
    try:
        assert path.stat().st_mode & 0o777 == 0o600
    finally:
        server.stop()
        shutil.rmtree(path.parent, ignore_errors=True)


def test_oversize_request_over_socket_is_rejected(keypair: Keypair) -> None:
    spaths = _profile(keypair)
    with Running(spaths), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        sock.connect(str(spaths.socket))
        sock.sendall(b'{"op":"sign","tx":"' + b"A" * 9_000 + b'"}\n')
        reply = sock.makefile("rb").readline()

    assert json.loads(reply) == {"rejected": "request too large"}


def test_client_reports_missing_signer(tmp_path: Path) -> None:
    client = SignerClient(tmp_path / "none.sock")

    with pytest.raises(SignerUnavailableError, match="not running"):
        client.pubkey()


def test_client_refuses_non_socket(tmp_path: Path) -> None:
    fake = tmp_path / "s.sock"
    fake.write_text("x")

    with pytest.raises(SignerUnavailableError, match="not a socket"):
        SignerClient(fake).pubkey()


def test_client_for_profile_uses_signer_socket(tmp_path: Path) -> None:
    paths = ProfilePaths(PROFILE, tmp_path)

    assert SignerClient.for_profile(paths)._path == tmp_path / "signer" / "signer.sock"


def test_slow_client_times_out_without_blocking_others(keypair: Keypair) -> None:
    spaths = _profile(keypair)
    with Running(spaths), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as idle:
        idle.connect(str(spaths.socket))  # tidak pernah mengirim newline
        assert SignerClient(spaths.socket).pubkey() == str(keypair.pubkey())
