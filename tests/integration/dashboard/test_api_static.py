"""SPA statis `/app` (U1): index untuk rute klien, aset immutable, CSP ketat, tanpa traversal."""

import socket
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from taos.dashboard.static import WebApp
from tests.integration.dashboard.seed import make_profile
from tests.integration.dashboard.test_server import serving

INDEX = b"<!doctype html><script type=module src=/app/assets/index-abc123.js></script>"
JS = b"console.log('ui')"


STABLE = (
    "favicon.svg",
    "favicon.ico",
    "apple-touch-icon.png",
    "icon-192.png",
    "icon-512.png",
    "manifest.json",
)


@pytest.fixture
def build(tmp_path: Path) -> Path:
    root = tmp_path / "webapp"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_bytes(INDEX)
    (root / "assets" / "index-abc123.js").write_bytes(JS)
    (root / "assets" / "app-1f2e.css").write_bytes(b"body{}")
    (root / "assets" / "font-9a.woff2").write_bytes(b"wOF2")
    (root / "assets" / "evil.exe").write_bytes(b"MZ")
    for name in STABLE:
        (root / "assets" / name).write_bytes(b"icon")
    (tmp_path / "secret.txt").write_text("outside the build", encoding="utf-8")
    return root


@pytest.fixture
def url(build: Path) -> Iterator[str]:
    make_profile("demo")
    with serving(("demo",), webapp=WebApp.load(build)) as base:
        yield base


@pytest.mark.parametrize("path", ["/app", "/app/", "/app/positions", "/app/profiles/demo/risk"])
def test_client_routes_return_index_without_auth(url: str, path: str) -> None:
    response = httpx.get(url + path)

    assert response.status_code == 200
    assert response.content == INDEX
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["cache-control"] == "no-cache"


def test_security_headers_on_app(url: str) -> None:
    headers = httpx.get(url + "/app").headers
    csp = headers["content-security-policy"]

    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "'unsafe-inline'" not in csp
    assert "frame-ancestors 'none'" in csp
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["x-frame-options"] == "DENY"


@pytest.mark.parametrize(
    ("name", "mime"),
    [("index-abc123.js", "text/javascript"), ("app-1f2e.css", "text/css"),
     ("font-9a.woff2", "font/woff2")],
)  # fmt: skip
def test_assets_are_immutable_with_correct_mime(url: str, name: str, mime: str) -> None:
    response = httpx.get(f"{url}/app/assets/{name}")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(mime)
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.parametrize(
    ("name", "mime"),
    [("favicon.svg", "image/svg+xml"), ("favicon.ico", "image/x-icon"),
     ("apple-touch-icon.png", "image/png"), ("icon-192.png", "image/png"),
     ("icon-512.png", "image/png"), ("manifest.json", "application/json")],
)  # fmt: skip
def test_icons_and_manifest_are_revalidated_not_immutable(url: str, name: str, mime: str) -> None:
    """Nama tanpa hash (dari web/public): ikon baru harus terlihat tanpa menunggu cache 1 tahun."""
    response = httpx.get(f"{url}/app/assets/{name}")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(mime)
    assert response.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize(
    "path",
    [
        "/app/assets/../index.html",
        "/app/assets/..%2fsecret.txt",
        "/app/assets/%2e%2e/%2e%2e/secret.txt",
        "/app/assets/..\\secret.txt",
        "/app/assets//etc/passwd",
        "/app/assets/evil.exe",
        "/app/assets/missing.js",
        "/app/assets/",
        "/app/../secret.txt",
        "/app/%00",
    ],
)
def test_traversal_and_unknown_assets_are_404(url: str, path: str) -> None:
    parts = urlsplit(url)
    # Socket mentah: httpx menormalkan `..` sebelum mengirim, kita ingin path apa adanya.
    with socket.create_connection((parts.hostname or "", parts.port or 0), timeout=5) as sock:
        sock.sendall(
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode()
        )
        reply = b""
        while chunk := sock.recv(65536):
            reply += chunk

    status = reply.split(b"\r\n", 1)[0]
    assert b" 404 " in status, (path, status)
    assert b"outside the build" not in reply
    assert b"MZ" not in reply.split(b"\r\n\r\n", 1)[-1]


def test_not_built_page(tmp_path: Path) -> None:
    make_profile("demo")
    with serving(("demo",), webapp=WebApp.load(tmp_path / "nothing")) as base:
        response = httpx.get(base + "/app/anything")

    assert response.status_code == 200
    assert "UI not built" in response.text


def test_app_respects_host_allowlist(url: str) -> None:
    response = httpx.get(url + "/app", headers={"Host": "evil.example"})

    assert response.status_code == 421


def test_classic_page_moves_to_legacy_when_a_build_exists(url: str) -> None:
    # Keputusan operator (B58): dengan build SPA, `/` mengalihkan ke /app/; halaman lama di /legacy
    # dengan auth dan CSP yang sama seperti dulu.
    root = httpx.get(url + "/", follow_redirects=False)
    legacy = httpx.get(url + "/legacy")

    assert root.status_code == 302
    assert root.headers["location"] == "/app/"
    assert legacy.status_code == 401
    assert "default-src 'none'" in legacy.headers["content-security-policy"]
