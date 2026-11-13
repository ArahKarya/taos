"""Hosting SPA ter-build (U1): `/app` dan `/app/*` -> index.html, `/app/assets/*` -> berkas hash.

Berkas dicari HANYA di daftar isi `webapp/assets/` (nama datar, tanpa subfolder) yang dibangun
dari paket, bukan dengan menyambung path permintaan ke disk: `..`, `%2f`, backslash, NUL, atau
symlink tidak pernah bisa keluar dari folder. Tanpa build: halaman polos "UI not built".
"""

import base64
import hashlib
import re
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import PurePosixPath

from taos.dashboard.httpresp import APP_SECURITY, Response

APP = "/app"
ASSETS = "/app/assets/"
MAX_ASSET_BYTES = 8 * 1024 * 1024
IMMUTABLE = ("Cache-Control", "public, max-age=31536000, immutable")
NO_CACHE = ("Cache-Control", "no-cache")
# Berkas web/public tanpa hash di nama (ikon, manifest PWA): divalidasi ulang, bukan immutable,
# agar ikon baru terlihat tanpa menunggu cache setahun. Nama ber-hash Vite tetap immutable.
STABLE_ASSETS = frozenset({"favicon.svg", "favicon.ico", "apple-touch-icon.png", "icon-192.png",
                           "icon-512.png", "manifest.json"})  # fmt: skip
MIME = {
    ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2", ".woff": "font/woff", ".svg": "image/svg+xml",
    ".png": "image/png", ".ico": "image/x-icon", ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8",
    ".webp": "image/webp", ".html": "text/html; charset=utf-8",
}  # fmt: skip
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
NOT_BUILT = (
    "<!doctype html><meta charset=utf-8><title>TAOS</title>"
    "<p>UI not built. Build the web app into src/taos/dashboard/webapp/ (see the runbook);"
    ' the classic dashboard is at <a href="/">/</a>.</p>\n'
)


def webapp_root() -> Traversable:
    return resources.files("taos.dashboard").joinpath("webapp")


_STYLE = re.compile(rb"<style>(.*?)</style>", re.DOTALL)
FORBIDDEN_CSP = (
    "default-src 'none'; style-src '{hash}'; img-src 'none'; base-uri 'none';"
    " form-action 'none'; frame-ancestors 'none'"
)


def forbidden_page(data: bytes | None) -> tuple[bytes, str] | None:
    """`403.html` build SPA: tanpa skrip, tepat satu blok `<style>` polos. Hash sha256 blok itu
    dihitung dari berkasnya (tidak di-hard-code) dan menjadi satu-satunya `style-src`. Berkas lain
    bentuk = None (403 polos)."""
    if data is None or b"<script" in data.lower() or data.lower().count(b"<style") != 1:
        return None
    found = _STYLE.findall(data)
    if len(found) != 1:
        return None
    digest = base64.b64encode(hashlib.sha256(found[0]).digest()).decode("ascii")
    return data, FORBIDDEN_CSP.format(hash=f"sha256-{digest}")


@dataclass(frozen=True)
class WebApp:
    """Isi build yang dimuat sekali saat start: index.html, 403.html, dan peta aset -> isi."""

    index: bytes | None
    assets: dict[str, bytes]
    forbidden: tuple[bytes, str] | None = None  # (isi 403.html, CSP-nya)

    @classmethod
    def load(cls, root: Traversable | None = None) -> "WebApp":
        base = root or webapp_root()
        index_file = base.joinpath("index.html")
        index = index_file.read_bytes() if index_file.is_file() else None
        page_file = base.joinpath("403.html")
        forbidden = forbidden_page(page_file.read_bytes() if page_file.is_file() else None)
        assets: dict[str, bytes] = {}
        folder = base.joinpath("assets")
        if folder.is_dir():
            for entry in folder.iterdir():
                if entry.is_file() and _NAME.match(entry.name) and _mime(entry.name):
                    data = entry.read_bytes()
                    if len(data) <= MAX_ASSET_BYTES:
                        assets[entry.name] = data
        return cls(index, assets, forbidden)


def _mime(name: str) -> str | None:
    return MIME.get(PurePosixPath(name).suffix.lower())


def is_app_path(path: str) -> bool:
    return path == APP or path.startswith(APP + "/")


def _not_found() -> Response:
    return Response(404, b"not found\n", security=APP_SECURITY, headers=(NO_CACHE,))


def serve(webapp: WebApp, path: str) -> Response:
    """`path` sudah tanpa query; jalur aneh (encoded, traversal, NUL) = 404."""
    if any(bad in path for bad in ("%", "\\", "\x00", "/..", "/./", "//")):
        return _not_found()
    if path.startswith(ASSETS):
        return _asset(webapp, path[len(ASSETS) :])
    if webapp.index is None:
        return Response(200, NOT_BUILT.encode("utf-8"), "text/html; charset=utf-8",
                        headers=(NO_CACHE,), security=APP_SECURITY)  # fmt: skip
    return Response(200, webapp.index, "text/html; charset=utf-8", headers=(NO_CACHE,),
                    security=APP_SECURITY)  # fmt: skip


def _asset(webapp: WebApp, name: str) -> Response:
    data = webapp.assets.get(name) if _NAME.match(name) else None
    mime = _mime(name)
    if data is None or mime is None:
        return _not_found()
    cache = NO_CACHE if name in STABLE_ASSETS else IMMUTABLE
    return Response(200, data, mime, headers=(cache,), security=APP_SECURITY)


def forbidden_response(webapp: WebApp, path: str, accept: str | None) -> Response | None:
    """Navigasi browser (Accept text/html) ke `/`, `/legacy`, atau `/app*` yang ditolak: halaman
    403 build SPA. API dan klien lain tetap mendapat 403 polos/JSON."""
    if webapp.forbidden is None or "text/html" not in (accept or ""):
        return None
    if not (path in {"/", "/legacy"} or is_app_path(path)):
        return None
    body, csp = webapp.forbidden
    security = (("Content-Security-Policy", csp), *APP_SECURITY[1:])
    return Response(403, body, "text/html; charset=utf-8", headers=(NO_CACHE,), security=security)
