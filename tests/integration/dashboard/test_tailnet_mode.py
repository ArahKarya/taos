"""`dashboard.auth: tailnet` (B58): identitas = alamat peer socket Tailscale, tanpa token/login.

Tanpa token, Host allowlist dan penolakan cross-site adalah satu-satunya pelindung terhadap
DNS rebinding / halaman jahat di browser operator: diuji di sini untuk setiap jenis route.
"""

import socket
from collections.abc import Iterator
from urllib.parse import urlsplit

import httpx
import pytest

from taos.dashboard.app import DashboardApp
from taos.dashboard.guards import peer_allowed
from tests.integration.dashboard.seed import TOKEN, make_profile, seed_journal
from tests.integration.dashboard.test_server import serving


@pytest.fixture
def url() -> Iterator[str]:
    seed_journal(make_profile("demo", token=None))  # tanpa dashboard.token sama sekali
    seed_journal(make_profile("live", token=None))
    with serving(("demo", "live"), auth_mode="tailnet") as base:
        yield base


def test_no_token_needed_and_all_profiles_visible(url: str) -> None:
    body = httpx.get(f"{url}/api/v1/session").json()

    assert body["data"]["auth"] == "tailnet"
    assert body["data"]["login_required"] is False
    assert body["data"]["peer"] == "127.0.0.1"
    assert body["data"]["profiles"] == ["demo", "live"]
    assert httpx.get(f"{url}/api/v1/profiles/live/positions").status_code == 200
    assert httpx.get(f"{url}/").status_code == 200


def test_login_is_not_used_and_logout_is_a_noop(url: str) -> None:
    login = httpx.post(f"{url}/api/v1/login", json={"token": TOKEN})
    logout = httpx.post(f"{url}/api/v1/logout")

    assert login.status_code == 409
    assert login.json()["error"]["code"] == "login_not_used"
    assert "set-cookie" not in login.headers
    assert logout.status_code == 200
    assert logout.json()["data"] == {"logged_out": True}


ROUTES = ["/", "/api/summary.json", "/api/v1/session", "/api/v1/profiles/demo/overview",
          "/api/v1/stream", "/app", "/app/assets/x.js"]  # fmt: skip


@pytest.mark.parametrize("path", ROUTES)
def test_rebinding_host_is_421_on_every_route(url: str, path: str) -> None:
    response = httpx.get(url + path, headers={"Host": "evil.example"})

    assert response.status_code == 421


@pytest.mark.parametrize("path", ROUTES)
def test_cross_site_fetch_is_403_on_every_route(url: str, path: str) -> None:
    response = httpx.get(url + path, headers={"Sec-Fetch-Site": "cross-site"})

    assert response.status_code == 403
    assert "BTC/USDT" not in response.text


def test_rebinding_and_cross_site_post_are_refused(url: str) -> None:
    host = httpx.post(f"{url}/api/v1/logout", headers={"Host": "evil.example"})
    site = httpx.post(f"{url}/api/v1/logout", headers={"Sec-Fetch-Site": "cross-site"})
    origin = httpx.post(f"{url}/api/v1/logout", headers={"Origin": "http://evil.example"})

    assert host.status_code == 421
    assert site.status_code == 403
    assert origin.status_code == 403


def test_forwarded_headers_never_change_the_peer(url: str) -> None:
    spoof = {
        "X-Forwarded-For": "100.100.1.1", "X-Real-IP": "100.100.1.1",
        "CF-Connecting-IP": "100.100.1.1", "Forwarded": "for=100.100.1.1",
    }  # fmt: skip
    body = httpx.get(f"{url}/api/v1/session", headers=spoof).json()

    assert body["data"]["peer"] == "127.0.0.1"


@pytest.mark.parametrize(
    ("peer", "allowed", "expected"),
    [
        ("127.0.0.1", (), True),
        ("::1", (), True),
        ("100.101.102.103", (), True),
        ("::ffff:100.101.102.103", (), True),
        ("fd7a:115c:a1e0::1234", (), True),
        ("192.168.1.20", (), False),
        ("10.0.0.5", (), False),
        ("100.63.255.255", (), False),
        ("8.8.8.8", (), False),
        ("fd7a:115c:a1e1::1", (), False),
        ("garbage", (), False),
        ("100.101.102.103", ("100.101.102.103",), True),
        ("100.101.102.104", ("100.101.102.103",), False),
        ("127.0.0.1", ("100.101.102.103",), True),
    ],
)
def test_peer_rules(peer: str, allowed: tuple[str, ...], expected: bool) -> None:
    assert peer_allowed(peer, allowed) is expected


def _raw_get(url: str, path: str) -> bytes:
    parts = urlsplit(url)
    with socket.create_connection((parts.hostname or "", parts.port or 0), timeout=5) as sock:
        sock.sendall(
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode()
        )
        data = b""
        while chunk := sock.recv(65536):
            data += chunk
    return data


def test_peer_outside_allowlist_is_403_before_anything(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_journal(make_profile("demo", token=None))
    # Loopback pun ditolak bila dianggap bukan peer sah: simulasikan peer LAN lewat penjaga.
    monkeypatch.setattr("taos.dashboard.server.peer_allowed", lambda _p, _a: False)
    with serving(("demo",), auth_mode="tailnet") as base:
        for path in ROUTES:
            reply = _raw_get(base, path)
            assert reply.split(b"\r\n", 1)[0].endswith(b"403 Forbidden"), path
            assert b"BTC/USDT" not in reply


def test_allowed_peers_config_reaches_the_guard() -> None:
    seed_journal(make_profile("demo", token=None))
    app = DashboardApp.create(("demo",), auth_mode="tailnet", allowed_peers=("100.101.102.103",))

    assert app.allowed_peers == ("100.101.102.103",)
    assert not peer_allowed("100.101.102.104", app.allowed_peers)


def test_token_mode_is_unchanged() -> None:
    seed_journal(make_profile("demo"))
    with serving(("demo",)) as base:
        anonymous = httpx.get(f"{base}/api/v1/session")
        session = httpx.get(f"{base}/api/v1/session", headers={"Authorization": f"Bearer {TOKEN}"})

    assert anonymous.status_code == 401
    assert session.json()["data"]["auth"] == "token"
    assert session.json()["data"]["login_required"] is True
