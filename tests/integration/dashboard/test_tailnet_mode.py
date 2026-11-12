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
from taos.dashboard.guards import host_allowed, tailnet_verdict
from taos.dashboard.static import WebApp
from tests.integration.dashboard.seed import TOKEN, make_profile, seed_journal
from tests.integration.dashboard.test_server import serving


@pytest.fixture
def url() -> Iterator[str]:
    seed_journal(make_profile("demo", token=None))  # tanpa dashboard.token sama sekali
    seed_journal(make_profile("live", token=None))
    # Test berjalan dari loopback: perlu opt-in eksplisit (bawaan: loopback = ditolak).
    with serving(("demo", "live"), auth_mode="tailnet", trust_loopback=True) as base:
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
    origin = {"Origin": url}
    login = httpx.post(f"{url}/api/v1/login", json={"token": TOKEN}, headers=origin)
    logout = httpx.post(f"{url}/api/v1/logout", json={}, headers=origin)
    no_origin = httpx.post(f"{url}/api/v1/logout", json={})

    assert login.status_code == 409
    assert login.json()["error"]["code"] == "login_not_used"
    assert "set-cookie" not in login.headers
    assert logout.status_code == 200
    assert logout.json()["data"] == {"logged_out": True}
    assert no_origin.status_code == 403  # tailnet: tanpa Bearer, Origin wajib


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
    ("peer", "local", "allowed", "trust", "expected"),
    [
        ("100.101.102.103", "100.101.1.2", (), False, "accept"),
        ("::ffff:100.101.102.103", "100.101.1.2", (), False, "accept"),
        ("fd7a:115c:a1e0::1234", "fd7a:115c:a1e0::1", (), False, "accept"),
        ("127.0.0.1", "127.0.0.1", (), False, "reject"),
        ("::1", "::1", (), False, "reject"),
        ("127.0.0.1", "127.0.0.1", (), True, "accept"),
        # Proses lokal yang menyambung ke IP Tailscale milik Pi sendiri = bukan operator.
        ("100.101.1.2", "100.101.1.2", (), False, "reject"),
        ("100.101.1.2", "100.101.1.2", (), True, "accept"),
        ("192.168.1.20", "100.101.1.2", (), False, "reject"),
        ("100.63.255.255", "100.101.1.2", (), False, "reject"),
        ("fd7a:115c:a1e1::1", "fd7a:115c:a1e0::1", (), False, "reject"),
        ("garbage", "100.101.1.2", (), False, "reject"),
        ("100.101.102.103", "100.101.1.2", ("100.101.102.103",), False, "accept"),
        ("100.101.102.104", "100.101.1.2", ("100.101.102.103",), False, "exclude"),
        ("127.0.0.1", "127.0.0.1", ("100.101.102.103",), True, "accept"),
    ],
)
def test_peer_verdicts(
    peer: str, local: str, allowed: tuple[str, ...], trust: bool, expected: str
) -> None:
    assert tailnet_verdict(peer, local, allowed, trust_loopback=trust) == expected


def test_localhost_host_is_refused_in_tailnet_mode_without_trust() -> None:
    bound = "100.101.1.2"
    strict = {"bound": bound, "allowed": ("pi.tail1.ts.net",), "loopback_names": False}

    assert not host_allowed("localhost", **strict)
    assert not host_allowed("127.0.0.1:8787", **strict)
    assert not host_allowed("100.101.1.3", **strict)
    assert host_allowed("100.101.1.2:8787", **strict)
    assert host_allowed("pi.tail1.ts.net", **strict)
    assert host_allowed("localhost", bound, (), loopback_names=True)


def _raw_get(url: str, path: str) -> bytes:
    parts = urlsplit(url)
    with socket.create_connection((parts.hostname or "", parts.port or 0), timeout=5) as sock:
        request = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
        try:
            sock.sendall(request.encode())
            data = b""
            while chunk := sock.recv(65536):
                data += chunk
        except ConnectionResetError:
            return b""
    return data


def test_loopback_peer_is_closed_silently_by_default() -> None:
    seed_journal(make_profile("demo", token=None))
    with serving(("demo",), auth_mode="tailnet") as base:
        replies = [_raw_get(base, path) for path in ROUTES]

    assert replies == [b""] * len(ROUTES)  # tanpa status, tanpa header: peer tidak belajar apa pun


def test_excluded_tailnet_peer_gets_a_friendly_403(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_journal(make_profile("demo", token=None))
    monkeypatch.setattr("taos.dashboard.server.tailnet_verdict", lambda *_a, **_k: "exclude")
    with serving(("demo",), auth_mode="tailnet") as base:
        for path in ROUTES:
            reply = _raw_get(base, path)
            assert reply.split(b"\r\n", 1)[0].endswith(b"403 Forbidden"), path
            assert b"BTC/USDT" not in reply


def test_allowed_peers_config_reaches_the_guard() -> None:
    seed_journal(make_profile("demo", token=None))
    app = DashboardApp.create(("demo",), auth_mode="tailnet", allowed_peers=("100.101.102.103",))

    assert app.allowed_peers == ("100.101.102.103",)
    assert not app.trust_loopback
    verdict = tailnet_verdict("100.101.102.104", "100.101.1.2", app.allowed_peers,
                              trust_loopback=False)  # fmt: skip
    assert verdict == "exclude"


def test_token_mode_is_unchanged() -> None:
    seed_journal(make_profile("demo"))
    with serving(("demo",)) as base:
        anonymous = httpx.get(f"{base}/api/v1/session")
        session = httpx.get(f"{base}/api/v1/session", headers={"Authorization": f"Bearer {TOKEN}"})

    assert anonymous.status_code == 401
    assert session.json()["data"]["auth"] == "token"
    assert session.json()["data"]["login_required"] is True


NAVIGATION = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate",
              "Sec-Fetch-Dest": "document"}  # fmt: skip


@pytest.fixture
def app_url() -> Iterator[str]:
    seed_journal(make_profile("demo", token=None))
    webapp = WebApp(b"<!doctype html><title>shell</title>", {"x.js": b"1"})
    with serving(("demo",), auth_mode="tailnet", trust_loopback=True, webapp=webapp) as base:
        yield base


@pytest.mark.parametrize("path", ["/", "/app", "/app/", "/app/trading/demo"])
def test_link_from_another_app_opens_the_shell(app_url: str, path: str) -> None:
    url = app_url
    # Tautan yang diketuk dari aplikasi/situs lain (chat, email) tiba sebagai navigasi tingkat
    # atas `cross-site`. Cangkang SPA dan redirect `/` tidak memuat data, jadi harus terbuka;
    # tanpa ini operator melihat "cross-site requests are refused" di HP.
    response = httpx.get(url + path, headers=NAVIGATION, follow_redirects=False)

    assert response.status_code in (200, 302)
    assert "BTC/USDT" not in response.text


@pytest.mark.parametrize(
    "path",
    ["/api/v1/session", "/api/v1/profiles/demo/overview", "/api/v1/stream", "/api/summary.json",
     "/legacy", "/app/assets/x.js"],
)  # fmt: skip
def test_cross_site_navigation_never_reaches_data_routes(app_url: str, path: str) -> None:
    url = app_url
    response = httpx.get(url + path, headers=NAVIGATION)

    assert response.status_code == 403


def test_cross_site_navigation_needs_a_real_document_load(app_url: str) -> None:
    url = app_url
    # iframe, fetch dan subresource lintas situs tetap ditolak walau menuju cangkang.
    for headers in (
        {**NAVIGATION, "Sec-Fetch-Dest": "iframe"},
        {**NAVIGATION, "Sec-Fetch-Mode": "no-cors"},
        {**NAVIGATION, "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"},
    ):
        assert httpx.get(f"{url}/app/", headers=headers).status_code == 403
    post = httpx.post(f"{url}/api/v1/logout", json={}, headers={**NAVIGATION, "Origin": url})
    assert post.status_code == 403


def test_without_a_build_the_root_page_stays_refused_cross_site(url: str) -> None:
    # Tanpa build, `/` adalah halaman lama yang memuat data: tetap ditolak.
    assert httpx.get(f"{url}/", headers=NAVIGATION).status_code == 403
