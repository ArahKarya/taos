"""`/api/v1/stream` SSE (U1): event, kuota stream terpisah, umur maksimum, shutdown bersih."""

import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

import httpx
import pytest

from taos.dashboard.app import MAX_CONNECTIONS, MAX_PER_IP, DashboardApp
from taos.dashboard.daemon import DaemonReader
from taos.dashboard.server import make_server
from taos.dashboard.stream import StreamSettings
from tests.integration.dashboard.api_seed import fake_daemon, seed_api
from tests.integration.dashboard.seed import TOKEN, make_profile

AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _events(raw: str) -> list[tuple[str, dict[str, object]]]:
    found: list[tuple[str, dict[str, object]]] = []
    for block in raw.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            found.append((lines["event"], json.loads(lines["data"])))
    return found


@contextmanager
def _serve(
    settings: StreamSettings,
    *,
    max_connections: int = MAX_CONNECTIONS,
    max_per_ip: int = MAX_PER_IP,
) -> Iterator[tuple[str, object]]:
    paths = make_profile("demo")
    seed_api(paths)
    app = DashboardApp.create(("demo",), stream=settings,
                              daemon=DaemonReader(caller=fake_daemon()),
                              max_connections=max_connections, max_per_ip=max_per_ip)  # fmt: skip
    srv = make_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


@pytest.fixture
def server() -> Iterator[tuple[str, object]]:
    settings = StreamSettings(interval_s=1, heartbeat_s=1, max_duration_s=2, max_streams=1,
                              max_streams_per_ip=1)  # fmt: skip
    with _serve(settings) as served:
        yield served


def _wait_for(check: Callable[[], bool], timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while not check():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
    return True


def _get_past_connection_cap(url: str, timeout_s: float = 3.0) -> httpx.Response:
    """GET yang mengulang selama jawabannya 503 kuota KONEKSI (Retry-After: 1).

    Slot koneksi permintaan sebelumnya dilepas server sesudah klien menutup, jadi di bawah
    beban permintaan berikutnya bisa sesaat melihat kuota penuh. Bila stream memakan slot
    koneksi biasa (kuota tergabung), slot itu tidak pernah kembali dan jawaban terakhir tetap
    503 koneksi: test tetap merah.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        response = httpx.get(url, headers=AUTH, timeout=10)
        transient = response.status_code == 503 and response.headers.get("retry-after") == "1"
        if not transient or time.monotonic() >= deadline:
            return response
        time.sleep(0.05)


def test_stream_sends_hello_overview_heartbeat_then_bye(server: tuple[str, object]) -> None:
    url, _srv = server
    with httpx.stream("GET", f"{url}/api/v1/stream", headers=AUTH, timeout=10) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        raw = "".join(response.iter_text())

    events = _events(raw)
    names = [e[0] for e in events]
    assert raw.startswith("retry: 5000")
    assert names[0] == "hello"
    assert "overview" in names
    assert "heartbeat" in names
    assert events[-1] == ("bye", {"reason": "max_duration"})
    overview = next(data for name, data in events if name == "overview")
    assert overview["profile"] == "demo"
    assert isinstance(overview["overview"], dict)


def test_stream_requires_auth(server: tuple[str, object]) -> None:
    url, _srv = server
    response = httpx.get(f"{url}/api/v1/stream")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_stream_cap_is_separate_from_normal_connections() -> None:
    # Tepat SATU slot koneksi biasa dan satu slot stream; umur stream panjang supaya stream
    # pertama pasti masih hidup selama pemeriksaan (umur 2 dtk bisa habis di mesin sibuk).
    settings = StreamSettings(interval_s=1, heartbeat_s=1, max_duration_s=60, max_streams=1,
                              max_streams_per_ip=1)  # fmt: skip
    with _serve(settings, max_connections=1, max_per_ip=1) as (url, srv):
        active_streams = srv.active_streams  # pyright: ignore[reportAttributeAccessIssue]
        with httpx.stream("GET", f"{url}/api/v1/stream", headers=AUTH, timeout=10) as first:
            # Simpan iteratornya: generator `iter_lines()` yang dibuang langsung ditutup GC dan
            # ikut menutup respons, sehingga server melepas slot stream di tengah pemeriksaan.
            lines = first.iter_lines()
            next(lines)
            assert _wait_for(lambda: active_streams() == 1)
            # Stream sudah pindah ke kuotanya sendiri: satu-satunya slot biasa harus bebas.
            normal = _get_past_connection_cap(f"{url}/api/v1/session")
            busy = _get_past_connection_cap(f"{url}/api/v1/stream")
            active = active_streams()
            assert next(lines) is not None  # stream pertama masih hidup sampai akhir

    assert normal.status_code == 200, normal.text  # stream tidak memakan slot koneksi biasa
    assert busy.status_code == 503
    assert busy.json()["error"]["code"] == "stream_busy"
    assert busy.headers["retry-after"] == "30"
    assert active == 1


def test_stream_slot_is_released_after_the_stream(server: tuple[str, object]) -> None:
    url, srv = server
    with httpx.stream("GET", f"{url}/api/v1/stream", headers=AUTH, timeout=10) as response:
        "".join(response.iter_text())
    deadline = time.monotonic() + 3
    while srv.active_streams() and time.monotonic() < deadline:  # pyright: ignore[reportAttributeAccessIssue]
        time.sleep(0.05)

    assert srv.active_streams() == 0  # pyright: ignore[reportAttributeAccessIssue]


def test_normal_requests_keep_their_deadline() -> None:
    make_profile("demo")
    app = DashboardApp.create(("demo",), request_deadline_s=1.0, request_timeout_s=5.0)
    srv = make_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    parts = urlsplit(f"http://127.0.0.1:{srv.server_address[1]}")
    try:
        with socket.create_connection((parts.hostname or "", parts.port or 0), timeout=5) as sock:
            sock.sendall(b"GET /api/v1/session HTTP/1.1\r\nHost: 127.0.0.1\r\n")
            start = time.monotonic()
            for _ in range(8):  # header menetes: tiap baca di bawah timeout, total lewat tenggat
                time.sleep(0.3)
                try:
                    sock.sendall(b"X-Drip: 1\r\n")
                except OSError:
                    break
            try:
                closed = sock.recv(1) == b""
            except ConnectionResetError:
                closed = True
            elapsed = time.monotonic() - start
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)

    assert closed
    assert elapsed < 3


def test_shutdown_ends_streams_with_bye() -> None:
    paths = make_profile("demo")
    seed_api(paths)
    settings = StreamSettings(interval_s=1, heartbeat_s=1, max_duration_s=60)
    app = DashboardApp.create(("demo",), stream=settings, daemon=DaemonReader(caller=fake_daemon()))
    srv = make_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    collected: list[str] = []
    with httpx.stream("GET", f"{url}/api/v1/stream", headers=AUTH, timeout=10) as response:
        lines = response.iter_lines()
        collected.append(next(lines))
        srv.shutdown()
        collected.extend(lines)
    srv.server_close()
    thread.join(5)

    assert any('"reason":"shutdown"' in line for line in collected)
