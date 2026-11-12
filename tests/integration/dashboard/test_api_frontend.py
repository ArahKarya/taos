"""Permintaan frontend U1: bundle build nyata, 403.html ber-hash, `/` -> `/app/`, `/legacy`,
`mark_price` posisi, filter trades, riwayat kill switch."""

import base64
import hashlib
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from taos.dashboard.daemon import DaemonReader
from taos.dashboard.static import WebApp, forbidden_page
from taos.runtime import profile_lock
from tests.integration.dashboard.api_seed import fake_daemon, seed_api
from tests.integration.dashboard.seed import TOKEN, make_profile
from tests.integration.dashboard.test_server import serving

AUTH = {"Authorization": f"Bearer {TOKEN}"}
STYLE = b"body{font-family:Inter,sans-serif;color:#eee;background:#111}"
FORBIDDEN = (
    b"<!doctype html><html><head><style>" + STYLE + b"</style></head><body>403</body></html>"
)
BUNDLE = {
    "index-B7xQ2k9a.js": "text/javascript",
    "index-Cm3fP0aZ.css": "text/css",
    "inter-latin-400-normal-Dx4kXJAl.woff2": "font/woff2",
    "logo-a1b2c3.svg": "image/svg+xml",
    "icon-192-9f8e7d.png": "image/png",
    "manifest-0a1b2c.json": "application/json",
    "offline-1a2b3c.html": "text/html",
}


def _bundle(root: Path, *, forbidden: bytes | None = FORBIDDEN) -> Path:
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_bytes(
        b'<!doctype html><link rel="stylesheet" href="/app/assets/index-Cm3fP0aZ.css">'
        b'<script type="module" src="/app/assets/index-B7xQ2k9a.js"></script><div id="root"></div>'
    )
    for name in BUNDLE:
        (root / "assets" / name).write_bytes(b"x")
    if forbidden is not None:
        (root / "403.html").write_bytes(forbidden)
    return root


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    paths = make_profile("demo")
    seed_api(paths)
    webapp = WebApp.load(_bundle(tmp_path / "webapp"))
    with (
        profile_lock(paths),
        serving(("demo",), webapp=webapp, daemon=DaemonReader(caller=fake_daemon())) as base,
    ):
        yield base


@pytest.mark.parametrize(("name", "mime"), sorted(BUNDLE.items()))
def test_real_bundle_assets_have_correct_mime(url: str, name: str, mime: str) -> None:
    response = httpx.get(f"{url}/app/assets/{name}")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(mime)
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.parametrize("path", ["/app", "/app/", "/app/overview", "/app/p/demo/trades?x=1"])
def test_spa_fallback_serves_index(url: str, path: str) -> None:
    response = httpx.get(url + path)

    assert response.status_code == 200
    assert b'id="root"' in response.content
    csp = response.headers["content-security-policy"]
    assert "font-src 'self'" in csp
    assert "style-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "unsafe-inline" not in csp


def test_missing_asset_is_404_not_index(url: str) -> None:
    response = httpx.get(f"{url}/app/assets/index-OLDHASH.js")

    assert response.status_code == 404
    assert b'id="root"' not in response.content


def test_bare_host_redirects_to_app_and_legacy_keeps_old_page(url: str) -> None:
    root = httpx.get(url + "/", follow_redirects=False)
    legacy = httpx.get(url + "/legacy", headers=AUTH)
    legacy_anon = httpx.get(url + "/legacy")

    assert root.status_code == 302
    assert root.headers["location"] == "/app/"
    assert legacy.status_code == 200
    assert "BTC/USDT" in legacy.text
    assert legacy_anon.status_code == 401


def test_root_redirect_respects_host_allowlist(url: str) -> None:
    assert httpx.get(url + "/", headers={"Host": "evil.example"}).status_code == 421


def test_forbidden_page_hash_is_computed_from_the_file() -> None:
    found = forbidden_page(FORBIDDEN)
    expected = base64.b64encode(hashlib.sha256(STYLE).digest()).decode()

    assert found is not None
    assert f"style-src 'sha256-{expected}'" in found[1]
    assert "script-src" not in found[1]
    assert "default-src 'none'" in found[1]


@pytest.mark.parametrize(
    "page",
    [
        b"<html><body>no style</body></html>",
        b"<style>a{}</style><style>b{}</style>",
        b"<style>a{}</style><script>alert(1)</script>",
        b'<style media="x">a{}</style>',
    ],
)
def test_odd_forbidden_pages_fall_back_to_plain_403(page: bytes) -> None:
    assert forbidden_page(page) is None


def test_forbidden_peer_gets_403_page_for_browser_navigation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_profile("demo", token=None)
    webapp = WebApp.load(_bundle(tmp_path / "webapp"))
    monkeypatch.setattr("taos.dashboard.server.tailnet_verdict", lambda *_a, **_k: "exclude")
    html = {"Accept": "text/html,application/xhtml+xml"}
    with serving(("demo",), auth_mode="tailnet", webapp=webapp) as base:
        page = httpx.get(base + "/app/positions", headers=html)
        root = httpx.get(base + "/", headers=html)
        api = httpx.get(base + "/api/v1/session", headers=html)
        curl = httpx.get(base + "/app")

    assert page.status_code == root.status_code == 403
    assert page.content == FORBIDDEN
    assert "sha256-" in page.headers["content-security-policy"]
    assert api.status_code == 403
    assert api.json()["error"]["code"] == "forbidden"
    assert curl.status_code == 403
    assert curl.content != FORBIDDEN


def test_positions_have_fresh_mark_price_from_daemon_quote(url: str) -> None:
    data = httpx.get(f"{url}/api/v1/profiles/demo/positions", headers=AUTH).json()["data"]
    marks = {p["venue"]: (p["mark_price"], p["mark_age_s"]) for p in data}

    assert marks["paper"] == ("101.25", 0)
    assert marks["hl"] == (None, None)  # venue lain dari daemon: tidak ada tanda, bukan tebakan


def test_trades_filters(url: str) -> None:
    base = f"{url}/api/v1/profiles/demo/trades"
    hit = httpx.get(f"{base}?symbol=BTC/USDT", headers=AUTH).json()["data"]
    miss = httpx.get(f"{base}?symbol=ETH/USDT", headers=AUTH).json()["data"]
    strategy = httpx.get(f"{base}?strategy=nope", headers=AUTH).json()["data"]

    assert [t["id"] for t in hit] == ["t1"]
    assert miss == []
    assert strategy == []


def test_kill_switch_history(url: str) -> None:
    data = httpx.get(f"{url}/api/v1/profiles/demo/kill-switch", headers=AUTH).json()["data"]

    assert data[0]["venue"] == "hl"
    assert data[0]["mode"] == "kill"
    assert data[0]["trigger"] == "R15"
    assert data[0]["at"].endswith("Z")


def test_candles_refuse_unknown_symbol_or_venue_before_any_rpc(tmp_path: Path) -> None:
    paths = make_profile("demo")
    seed_api(paths)
    calls: list[str] = []
    reader = DaemonReader(caller=fake_daemon(calls))
    with profile_lock(paths), serving(("demo",), daemon=reader) as base:
        api = f"{base}/api/v1/profiles/demo/candles"
        symbol = httpx.get(f"{api}?symbol=DOGE/USDT&timeframe=1h", headers=AUTH)
        venue = httpx.get(f"{api}?symbol=BTC/USDT&timeframe=1h&venue=evil", headers=AUTH)
        known = httpx.get(f"{api}?symbol=BTC/USDT&timeframe=1h&venue=paper", headers=AUTH)

    assert symbol.status_code == venue.status_code == 400
    assert known.status_code == 200
    assert calls == ["candles"]  # hanya permintaan yang sah sampai ke daemon
