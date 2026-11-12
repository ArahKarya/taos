"""Hosting SPA ter-build (U1): `/app` dan `/app/*` -> index.html, `/app/assets/*` -> berkas hash.

Berkas dicari HANYA di daftar isi `webapp/assets/` (nama datar, tanpa subfolder) yang dibangun
dari paket, bukan dengan menyambung path permintaan ke disk: `..`, `%2f`, backslash, NUL, atau
symlink tidak pernah bisa keluar dari folder. Tanpa build: halaman polos "UI not built".
"""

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
MIME = {
    ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2", ".woff": "font/woff", ".svg": "image/svg+xml",
    ".png": "image/png", ".ico": "image/x-icon", ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8",
    ".webp": "image/webp",
}  # fmt: skip
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
NOT_BUILT = (
    "<!doctype html><meta charset=utf-8><title>TAOS</title>"
    "<p>UI not built. Build the web app into src/taos/dashboard/webapp/ (see the runbook);"
    ' the classic dashboard is at <a href="/">/</a>.</p>\n'
)


def webapp_root() -> Traversable:
    return resources.files("taos.dashboard").joinpath("webapp")


@dataclass(frozen=True)
class WebApp:
    """Isi build yang dimuat sekali saat start: index.html dan peta nama aset -> isi."""

    index: bytes | None
    assets: dict[str, bytes]

    @classmethod
    def load(cls, root: Traversable | None = None) -> "WebApp":
        base = root or webapp_root()
        index_file = base.joinpath("index.html")
        index = index_file.read_bytes() if index_file.is_file() else None
        assets: dict[str, bytes] = {}
        folder = base.joinpath("assets")
        if folder.is_dir():
            for entry in folder.iterdir():
                if entry.is_file() and _NAME.match(entry.name) and _mime(entry.name):
                    data = entry.read_bytes()
                    if len(data) <= MAX_ASSET_BYTES:
                        assets[entry.name] = data
        return cls(index, assets)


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
    return Response(200, data, mime, headers=(IMMUTABLE,), security=APP_SECURITY)
