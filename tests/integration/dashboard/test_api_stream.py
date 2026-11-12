"""`/api/v1/stream` SSE (U1): event, kuota stream terpisah, umur maksimum, shutdown bersih."""

import json
import socket
import threading
import time
from collections.abc import Iterator
from urllib.parse import urlsplit

import httpx
import pytest

from taos.dashboard.app import DashboardApp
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


@pytest.fixture
def server() -> Iterator[tuple[str, object]]:
    paths = make_profile("demo")
    seed_api(paths)
    settings = StreamSettings(interval_s=1, heartbeat_s=1, max_duration_s=2, max_streams=1,
                              max_streams_per_ip=1)  # fmt: skip
    app = DashboardApp.create(("demo",), stream=settings,
                              daemon=DaemonReader(caller=fake_daemon()))  # fmt: skip
    srv = make_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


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


def test_stream_cap_is_separate_from_normal_connections(server: tuple[str, object]) -> None:
    url, srv = server
    with httpx.stream("GET", f"{url}/api/v1/stream", headers=AUTH, timeout=10) as first:
        next(first.iter_lines())
        active = srv.active_streams()  # pyright: ignore[reportAttributeAccessIssue]
        busy = httpx.get(f"{url}/api/v1/stream", headers=AUTH)
        normal = httpx.get(f"{url}/api/v1/session", headers=AUTH)

    assert busy.status_code == 503
    assert busy.json()["error"]["code"] == "stream_busy"
    assert busy.headers["retry-after"] == "30"
    assert normal.status_code == 200  # stream tidak memakan slot koneksi biasa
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
