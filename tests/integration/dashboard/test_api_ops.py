"""Uji server sungguhan U1 (B58): kapasitas per alamat, pembebasan slot stream, log putus klien,
dan teks peringatan yang bisa diterjemahkan UI lewat `code`."""

import socket
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from taos.dashboard.app import DashboardApp
from taos.dashboard.daemon import DaemonReader
from taos.dashboard.server import make_server
from taos.dashboard.stream import StreamSettings
from taos.runtime import profile_lock
from tests.integration.dashboard.api_seed import fake_daemon, seed_api
from tests.integration.dashboard.seed import FIXED_NOW, TOKEN, make_profile
from tests.integration.dashboard.test_server import serving

AUTH = {"Authorization": f"Bearer {TOKEN}"}
ALERT_KEYS = {"code", "severity", "message", "venue", "symbol", "age_s", "count", "value",
              "limit", "mode"}  # fmt: skip


def _raw(url: str, path: str) -> bytes:
    parts = urlsplit(url)
    host = f"127.0.0.1:{parts.port}"
    with socket.create_connection((parts.hostname or "", parts.port or 0), timeout=10) as sock:
        request = (
            f"GET {path} HTTP/1.1\r\nHost: {host}\r\nAuthorization: Bearer {TOKEN}\r\n"
            "Connection: close\r\n\r\n"
        )
        data = b""
        try:
            sock.sendall(request.encode())
            while chunk := sock.recv(65536):
                data += chunk
        except ConnectionResetError:
            pass
    return data


def test_parallel_requests_from_one_address_always_get_a_status() -> None:
    seed_api(make_profile("demo"))
    # Batas kecil agar kelebihan pasti terjadi: kelebihan dijawab 503, bukan ditutup diam-diam.
    with (
        serving(("demo",), max_connections=4, max_per_ip=2) as base,
        ThreadPoolExecutor(20) as pool,
    ):
        replies = list(pool.map(lambda _i: _raw(base, "/api/v1/profiles/demo/overview"),
                                    range(20)))  # fmt: skip

    statuses = [r.split(b"\r\n", 1)[0] for r in replies]
    assert all(s.startswith(b"HTTP/1.") for s in statuses), statuses
    assert all(b" 200 " in s or b" 503 " in s for s in statuses), statuses
    busy = [r for r in replies if b" 503 " in r.split(b"\r\n", 1)[0]]
    assert busy, "expected some requests over the small cap"
    assert all(b"Retry-After: 1" in r for r in busy)


def test_default_caps_fit_several_tabs() -> None:
    app = DashboardApp.create(("x",), auth_mode="tailnet")

    assert app.max_per_ip >= 24  # 4 tab x (6 koneksi biasa)
    assert app.max_connections >= 48
    assert app.stream.max_streams_per_ip >= 4
    assert app.stream.max_streams >= 8


@pytest.fixture
def stream_server() -> Iterator[str]:
    paths = make_profile("demo")
    seed_api(paths)
    settings = StreamSettings(interval_s=5, heartbeat_s=15, max_duration_s=60, max_streams=1,
                              max_streams_per_ip=1)  # fmt: skip
    app = DashboardApp.create(("demo",), stream=settings, daemon=DaemonReader(caller=fake_daemon()))
    srv = make_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        with profile_lock(paths):
            yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def test_closed_stream_frees_its_slot_within_a_second(stream_server: str) -> None:
    with httpx.stream("GET", f"{stream_server}/api/v1/stream", headers=AUTH, timeout=10) as first:
        lines = first.iter_lines()
        # Sampai event overview pertama: server lalu menunggu ~5 s sebelum menulis lagi.
        while not next(lines).startswith('data: {"profile"'):
            pass
        time.sleep(0.2)
    closed_at = time.monotonic()
    status = 0
    while time.monotonic() - closed_at < 3:
        response = httpx.get(f"{stream_server}/api/v1/session", headers=AUTH)
        assert response.status_code == 200
        with httpx.stream("GET", f"{stream_server}/api/v1/stream", headers=AUTH, timeout=10) as r:
            status = r.status_code
        if status == 200:
            break
        time.sleep(0.1)
    elapsed = time.monotonic() - closed_at

    assert status == 200
    assert elapsed < 1.5


def test_client_disconnects_are_not_logged_as_tracebacks(capfd: pytest.CaptureFixture[str]) -> None:
    make_profile("demo")
    app = DashboardApp.create(("demo",))
    srv = make_server(app, "127.0.0.1", 0)
    try:
        for error in (BrokenPipeError(32, "Broken pipe"), ConnectionResetError(54, "reset")):
            try:
                raise error
            except OSError:
                srv.handle_error(None, ("127.0.0.1", 1))  # pyright: ignore[reportArgumentType]
        try:
            raise ValueError("real bug")
        except ValueError:
            srv.handle_error(None, ("127.0.0.1", 1))  # pyright: ignore[reportArgumentType]
    finally:
        srv.server_close()

    err = capfd.readouterr().err
    assert "BrokenPipeError" not in err
    assert "ConnectionResetError" not in err
    assert "ValueError" in err  # bug sungguhan tetap terlihat


def _alerts(base: str) -> list[dict[str, Any]]:
    body = httpx.get(f"{base}/api/v1/profiles/demo/overview", headers=AUTH).json()
    return body["data"]["alerts"]


def test_alerts_carry_structured_fields_and_complete_sentences() -> None:
    seed_api(make_profile("demo"))
    with serving(("demo",)) as base:
        alerts = _alerts(base)

    assert alerts
    for alert in alerts:
        assert set(alert) == ALERT_KEYS
        message = str(alert["message"])
        assert message.endswith("."), message
        assert not any(ch.isdigit() for ch in message.replace("R5", "").replace("R15", "")), message
    fee = next(a for a in alerts if a["code"] == "unbooked_tx_fee")
    assert fee["count"] == 1
    kill = next(a for a in alerts if a["code"] == "kill_switch_active")
    assert kill["mode"] == "kill"


def test_stale_pnl_gives_age_as_a_number() -> None:
    paths = make_profile("demo")
    seed_api(paths)
    later = FIXED_NOW + timedelta(days=1)
    with profile_lock(paths), serving(("demo",), clock=lambda: later) as base:
        alerts = _alerts(base)

    stale = next(a for a in alerts if a["code"] == "stale_pnl")
    assert isinstance(stale["age_s"], int)
    assert stale["age_s"] > 86000
    assert stale["message"] == "The latest PnL snapshot is stale."


def test_risk_notes_have_codes() -> None:
    seed_api(make_profile("demo"))
    with serving(("demo",)) as base:
        limits = httpx.get(f"{base}/api/v1/profiles/demo/risk", headers=AUTH).json()["data"]

    for row in limits["limits"]:
        assert "note_code" in row
        assert (row["note"] is None) == (row["note_code"] is None)
