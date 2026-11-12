"""Dashboard dengan TLS (B58): HTTPS, cookie `Secure`, HSTS, handshake terbatas tenggat."""

import socket
import ssl
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from taos.dashboard.app import DashboardApp
from taos.dashboard.server import make_server
from taos.dashboard.tls import TlsFiles, TlsProvider
from tests.integration.dashboard.seed import TOKEN, make_profile
from tests.unit.dashboard.certs import write_cert


@pytest.fixture
def tls_server(tmp_path: Path) -> Iterator[tuple[str, Path, DashboardApp]]:
    make_profile("demo")
    cert, key = write_cert(tmp_path, name="localhost")
    provider = TlsProvider(TlsFiles(cert, key))
    provider.start()
    app = DashboardApp.create(("demo",), tls=provider, request_deadline_s=3.0, max_failures=2)
    srv = make_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://localhost:{srv.server_address[1]}", cert, app
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def _client(cert: Path) -> httpx.Client:
    return httpx.Client(verify=ssl.create_default_context(cafile=str(cert)))


def test_https_login_sets_secure_cookie_and_hsts(
    tls_server: tuple[str, Path, DashboardApp],
) -> None:
    url, cert, _app = tls_server
    origin = {"Origin": url, "Sec-Fetch-Site": "same-origin"}
    with _client(cert) as client:
        login = client.post(f"{url}/api/v1/login", json={"token": TOKEN}, headers=origin)
        session = client.get(f"{url}/api/v1/session").json()
        page = client.get(f"{url}/?token={TOKEN}", follow_redirects=False)

    assert login.status_code == 200
    assert "; Secure" in login.headers["set-cookie"]
    assert "; Secure" in page.headers["set-cookie"]  # alur ?token= lama juga
    hsts = login.headers["strict-transport-security"]
    assert hsts.startswith("max-age=")
    assert "includeSubDomains" not in hsts
    assert "preload" not in hsts
    assert session["data"]["tls"] is True
    status = session["data"]["tls_status"]
    assert status["days_left"] >= 58
    assert status["not_after"].endswith("Z")
    assert status["last_reload_error"] is None


def test_plain_http_to_tls_port_just_fails(tls_server: tuple[str, Path, DashboardApp]) -> None:
    url, _cert, _app = tls_server
    with pytest.raises(httpx.HTTPError):
        httpx.get(url.replace("https://", "http://") + "/api/v1/session", timeout=5)


def _port(url: str) -> int:
    return int(url.rsplit(":", 1)[1])


def test_slow_handshake_does_not_block_others_nor_count_as_failure(
    tls_server: tuple[str, Path, DashboardApp],
) -> None:
    url, cert, app = tls_server
    stalled = [socket.create_connection(("127.0.0.1", _port(url))) for _ in range(3)]
    garbage = socket.create_connection(("127.0.0.1", _port(url)))
    garbage.sendall(b"\x16\x03\x01garbage-not-a-client-hello" * 20)
    try:
        with _client(cert) as client:
            start = time.monotonic()
            ok = client.get(f"{url}/api/v1/session", headers={"Authorization": f"Bearer {TOKEN}"})
            elapsed = time.monotonic() - start
        assert ok.status_code == 200
        assert elapsed < 2
        assert not app.auth.blocked("127.0.0.1")  # handshake gagal bukan percobaan token
        stalled[0].settimeout(6)
        assert stalled[0].recv(1) == b""  # tenggat per koneksi memutus handshake yang diam
    finally:
        for sock in (*stalled, garbage):
            sock.close()
